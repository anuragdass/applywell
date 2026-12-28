from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from uuid import UUID

from pydantic import BaseModel, ValidationError
from sqlalchemy import (
    ColumnElement,
    DateTime,
    Interval,
    case,
    delete,
    exists,
    false,
    func,
    literal,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.accounts import lock_account, require_account
from applywell.db.clock import from_now, lease_until
from applywell.db.events import publish_event
from applywell.db.models import ResumeRecord
from applywell.db.profile_facts import discard_unconfirmed_resume_facts, replace_resume_facts
from applywell.schemas.events import ResumeChanged
from applywell.schemas.profile import ProposedFact, SettledFact
from applywell.schemas.stored_resumes import (
    LeftOutOfReading,
    NewResume,
    ReadAgainOutcome,
    ReadingWait,
    ResumeClaim,
    ResumeFailure,
    ResumeFile,
    ResumeReading,
    ResumeState,
    ResumeSummary,
)

_STATE = case(
    (ResumeRecord.read_at.is_not(None), ResumeState.READ.value),
    (ResumeRecord.failure.is_not(None), ResumeState.FAILED.value),
    (ResumeRecord.leased_until > func.clock_timestamp(), ResumeState.BEING_READ.value),
    else_=ResumeState.WAITING.value,
).label("state")
_SUMMARY = (
    ResumeRecord.id,
    ResumeRecord.file_name,
    ResumeRecord.format,
    ResumeRecord.size_bytes,
    ResumeRecord.uploaded_at,
    _STATE,
    ResumeRecord.failure,
)
_FILE = (ResumeRecord.file_name, ResumeRecord.format, ResumeRecord.content)


class UnreadableResumeError(Exception):
    def __init__(self, sought_id: UUID) -> None:
        super().__init__(f"the stored resume found by id {sought_id} does not fit its model")


async def keep_resume(
    session: AsyncSession, account_id: UUID, resume: NewResume, sha256: bytes
) -> ResumeSummary:
    await require_account(session, account_id)
    earlier_sha256 = await session.scalar(
        select(ResumeRecord.sha256).where(ResumeRecord.account_id == account_id).with_for_update()
    )
    statement = insert(ResumeRecord).values(
        account_id=account_id,
        file_name=resume.file_name,
        format=resume.format,
        size_bytes=len(resume.content),
        content=resume.content,
        sha256=sha256,
    )
    # Every column, so that nothing read from the earlier file outlives it, and a new id, so
    # that a reading of the earlier file finds nothing to write to.
    replacement = {
        column.name: statement.excluded[column.name]
        for column in ResumeRecord.__table__.columns
        if column.name != ResumeRecord.account_id.key
    }
    result = await session.execute(
        statement.on_conflict_do_update(
            index_elements=[ResumeRecord.account_id],
            set_=replacement,
            where=(ResumeRecord.sha256 != statement.excluded.sha256)
            | ResumeRecord.failure.is_not(None),
        ).returning(*_SUMMARY)
    )
    row = result.one_or_none()
    if row is None:
        # The same file: the conflict has locked its row, and only the name can be news.
        renamed = await session.execute(
            update(ResumeRecord)
            .where(
                ResumeRecord.account_id == account_id, ResumeRecord.file_name != resume.file_name
            )
            .values(file_name=resume.file_name)
            .returning(*_SUMMARY)
        )
        row = renamed.one_or_none()
        if row is None:
            unchanged = await session.execute(
                select(*_SUMMARY).where(ResumeRecord.account_id == account_id)
            )
            return _stored(ResumeSummary, unchanged.one(), account_id)
    # The same file read once more, after a failure, replaces its facts only when it succeeds.
    elif earlier_sha256 != sha256:
        await discard_unconfirmed_resume_facts(session, account_id)
    summary = _stored(ResumeSummary, row, account_id)
    await publish_event(session, account_id, ResumeChanged())
    return summary


async def find_resume_summary(session: AsyncSession, account_id: UUID) -> ResumeSummary | None:
    result = await session.execute(select(*_SUMMARY).where(ResumeRecord.account_id == account_id))
    row = result.one_or_none()
    return None if row is None else _stored(ResumeSummary, row, account_id)


async def load_resume_file(session: AsyncSession, account_id: UUID) -> ResumeFile | None:
    result = await session.execute(select(*_FILE).where(ResumeRecord.account_id == account_id))
    row = result.one_or_none()
    return None if row is None else _stored(ResumeFile, row, account_id)


async def find_resume_hash(session: AsyncSession, account_id: UUID) -> str | None:
    found = await session.scalar(
        select(ResumeRecord.sha256).where(ResumeRecord.account_id == account_id)
    )
    return None if found is None else found.hex()


async def load_resume_reading(session: AsyncSession, account_id: UUID) -> ResumeReading | None:
    result = await session.execute(
        select(ResumeRecord.extracted_text.label("text"), ResumeRecord.facts).where(
            ResumeRecord.account_id == account_id, ResumeRecord.read_at.is_not(None)
        )
    )
    row = result.one_or_none()
    return None if row is None else _stored(ResumeReading, row, account_id)


async def load_left_out(session: AsyncSession, account_id: UUID) -> LeftOutOfReading | None:
    result = await session.execute(
        select(
            ResumeRecord.extracted_text.label("text"),
            ResumeRecord.facts["dropped"].label("dropped"),
            # A reading kept before unused lines were noted has none to show.
            func.coalesce(ResumeRecord.facts["unused_lines"], literal([], JSONB)).label(
                "unused_lines"
            ),
            func.coalesce(ResumeRecord.facts["from_pictures"].as_boolean(), false()).label(
                "from_pictures"
            ),
        ).where(ResumeRecord.account_id == account_id, ResumeRecord.read_at.is_not(None))
    )
    row = result.one_or_none()
    return None if row is None else _stored(LeftOutOfReading, row, account_id)


async def remove_resume(session: AsyncSession, account_id: UUID, resume_id: UUID) -> bool:
    """False when another file has taken the place of the one asked for, and is kept."""
    await require_account(session, account_id)
    removed = await session.scalar(
        delete(ResumeRecord)
        .where(ResumeRecord.account_id == account_id, ResumeRecord.id == resume_id)
        .returning(ResumeRecord.id)
    )
    if removed is not None:
        await discard_unconfirmed_resume_facts(session, account_id)
        await publish_event(session, account_id, ResumeChanged())
        return True
    stored = select(ResumeRecord.id).where(ResumeRecord.account_id == account_id)
    return await session.scalar(stored) is None


async def read_resume_again(
    session: AsyncSession,
    account_id: UUID,
    resume_id: UUID,
    uploaded_at: datetime,
    *,
    as_scan: bool = False,
) -> ReadAgainOutcome:
    """The upload time, which reading again keeps, tells another file from an older page.

    `as_scan`: pictures of the pages may be read, so a file without text can be tried again.
    """
    await require_account(session, account_id)
    result = await session.execute(
        select(*_SUMMARY).where(ResumeRecord.account_id == account_id).with_for_update()
    )
    row = result.one_or_none()
    if row is None:
        return ReadAgainOutcome.REMOVED
    stored = _stored(ResumeSummary, row, account_id)
    if stored.id != resume_id:
        if stored.uploaded_at != uploaded_at:
            return ReadAgainOutcome.REPLACED
        return ReadAgainOutcome.UNCHANGED if stored.is_unfinished else ReadAgainOutcome.OUTDATED
    if not (stored.can_be_read_again or (as_scan and stored.is_scan)):
        return ReadAgainOutcome.UNCHANGED
    # A new id, so that a reading of the earlier one finds nothing to write to. The facts it
    # gave stay until another reading replaces them.
    await session.execute(
        update(ResumeRecord)
        .where(ResumeRecord.account_id == account_id)
        .values(
            id=func.uuidv7(),
            next_reading_at=func.now(),
            read_at=None,
            failure=None,
            extracted_text=None,
            facts=None,
        )
    )
    await publish_event(session, account_id, ResumeChanged())
    return ReadAgainOutcome.QUEUED


async def is_a_resume_unread(session: AsyncSession) -> bool:
    unread = exists().where(ResumeRecord.next_reading_at.is_not(None))
    return (await session.execute(select(unread))).scalar_one()


async def due_resume_ids(session: AsyncSession, limit: int) -> Sequence[UUID]:
    due = await session.scalars(
        select(ResumeRecord.id)
        .where(ResumeRecord.next_reading_at <= func.now())
        .order_by(ResumeRecord.next_reading_at, ResumeRecord.id)
        .limit(limit)
    )
    return due.all()


async def claim_resume_reading(
    session: AsyncSession, resume_id: UUID, lease_seconds: float
) -> ResumeClaim | None:
    # The account before the resume, the order in which its deletion reaches them.
    account_id = await session.scalar(
        select(ResumeRecord.account_id).where(ResumeRecord.id == resume_id)
    )
    if account_id is None or not await lock_account(session, account_id):
        return None
    lease_end = lease_until(lease_seconds)
    result = await session.execute(
        update(ResumeRecord)
        .where(
            ResumeRecord.id == resume_id,
            ResumeRecord.next_reading_at <= func.clock_timestamp(),
        )
        .values(
            next_reading_at=lease_end,
            leased_until=lease_end,
            unfinished_claims=ResumeRecord.unfinished_claims + 1,
        )
        .returning(ResumeRecord.leased_until, ResumeRecord.unfinished_claims)
    )
    row = result.one_or_none()
    if row is None:
        return None
    leased_until, attempt = row
    await publish_event(session, account_id, ResumeChanged())
    return ResumeClaim(
        resume_id=resume_id, account_id=account_id, leased_until=leased_until, attempt=attempt
    )


async def load_claimed_resume_file(session: AsyncSession, claim: ResumeClaim) -> ResumeFile | None:
    result = await session.execute(select(*_FILE).where(*_held_by(claim)))
    row = result.one_or_none()
    return None if row is None else _stored(ResumeFile, row, claim.resume_id)


async def finish_resume_reading(
    session: AsyncSession,
    claim: ResumeClaim,
    reading: ResumeReading,
    new_facts: Callable[[Sequence[SettledFact]], Sequence[ProposedFact]],
) -> bool:
    # So that nobody saves a fact between the reading of the confirmed ones and the offer.
    await lock_account(session, claim.account_id, one_at_a_time=True)
    finished = await _update_claimed(
        session,
        claim,
        {
            "read_at": func.now(),
            "extracted_text": reading.text,
            "facts": reading.facts.model_dump(mode="json"),
            "next_reading_at": None,
            "unfinished_claims": 0,
        },
    )
    if not finished:
        return False
    await replace_resume_facts(session, claim.account_id, new_facts)
    # Publishing holds its lock until commit, so it comes after the facts.
    await publish_event(session, claim.account_id, ResumeChanged())
    return True


async def fail_resume_reading(
    session: AsyncSession, claim: ResumeClaim, failure: ResumeFailure
) -> bool:
    return await _write_claimed(
        session,
        claim,
        {"failure": failure.value, "next_reading_at": None, "unfinished_claims": 0},
    )


async def wait_to_read_resume(session: AsyncSession, claim: ResumeClaim, wait: ReadingWait) -> bool:
    now = func.clock_timestamp(type_=DateTime(timezone=True))
    # Every reading that is asked for gets a new uuidv7 id, so the id tells when that was.
    asked_at = func.uuid_extract_timestamp(ResumeRecord.id, type_=DateTime(timezone=True))
    grown = func.least(
        func.greatest(now - asked_at, timedelta(seconds=wait.shortest_seconds)),
        timedelta(seconds=wait.longest_seconds),
        type_=Interval(),
    )
    delay = func.greatest(grown, timedelta(seconds=wait.stated_seconds), type_=Interval())
    return await _write_claimed(
        session,
        claim,
        {
            # Interval states no multiplication of its own, though Postgres has one.
            "next_reading_at": now + delay.op("*", return_type=Interval())(wait.stretch),
            "unfinished_claims": ResumeRecord.unfinished_claims - 1,
        },
    )


async def put_back_failed_resume_reading(
    session: AsyncSession, claim: ResumeClaim, delay_seconds: float
) -> bool:
    return await _write_claimed(session, claim, {"next_reading_at": from_now(delay_seconds)})


def _held_by(claim: ResumeClaim) -> tuple[ColumnElement[bool], ...]:
    # The lease end identifies the claim: a newer claim has another one.
    return (ResumeRecord.id == claim.resume_id, ResumeRecord.leased_until == claim.leased_until)


async def _write_claimed(
    session: AsyncSession, claim: ResumeClaim, changes: dict[str, object]
) -> bool:
    if not await _update_claimed(session, claim, changes):
        return False
    await publish_event(session, claim.account_id, ResumeChanged())
    return True


async def _update_claimed(
    session: AsyncSession, claim: ResumeClaim, changes: dict[str, object]
) -> bool:
    if not await lock_account(session, claim.account_id):
        return False
    written = await session.scalar(
        update(ResumeRecord)
        .where(*_held_by(claim))
        .values(**changes, leased_until=None)
        .returning(ResumeRecord.id)
    )
    return written is not None


def _stored[ModelT: BaseModel](model: type[ModelT], row: object, sought_id: UUID) -> ModelT:
    try:
        return model.model_validate(row)
    except ValidationError:
        raise UnreadableResumeError(sought_id) from None
