from collections.abc import Generator, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta
from uuid import UUID

from pydantic import BaseModel, ValidationError
from sqlalchemy import ColumnElement, DateTime, case, delete, exc, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.accounts import require_account
from applywell.db.models import ResumeRecord
from applywell.schemas.stored_resumes import (
    NewResume,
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


class ResumeWriteError(Exception):
    def __init__(self, database_error: str) -> None:
        super().__init__(f"the database refused a write to the resumes table: {database_error}")


async def keep_resume(
    session: AsyncSession, account_id: UUID, resume: NewResume, sha256: bytes
) -> ResumeSummary:
    await require_account(session, account_id)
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
    with _quoting_no_row():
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
                .where(ResumeRecord.account_id == account_id)
                .values(file_name=resume.file_name)
                .returning(*_SUMMARY)
            )
            row = renamed.one()
    return _stored(ResumeSummary, row, account_id)


async def find_resume_summary(session: AsyncSession, account_id: UUID) -> ResumeSummary | None:
    result = await session.execute(select(*_SUMMARY).where(ResumeRecord.account_id == account_id))
    row = result.one_or_none()
    return None if row is None else _stored(ResumeSummary, row, account_id)


async def load_resume_file(session: AsyncSession, account_id: UUID) -> ResumeFile | None:
    result = await session.execute(select(*_FILE).where(ResumeRecord.account_id == account_id))
    row = result.one_or_none()
    return None if row is None else _stored(ResumeFile, row, account_id)


async def load_resume_reading(session: AsyncSession, account_id: UUID) -> ResumeReading | None:
    result = await session.execute(
        select(ResumeRecord.extracted_text.label("text"), ResumeRecord.facts).where(
            ResumeRecord.account_id == account_id, ResumeRecord.read_at.is_not(None)
        )
    )
    row = result.one_or_none()
    return None if row is None else _stored(ResumeReading, row, account_id)


async def remove_resume(session: AsyncSession, account_id: UUID) -> None:
    await require_account(session, account_id)
    await session.execute(delete(ResumeRecord).where(ResumeRecord.account_id == account_id))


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
    # now() and not clock_timestamp(): both columns have to get the very same time.
    lease_end = func.now(type_=DateTime(timezone=True)) + timedelta(seconds=lease_seconds)
    with _quoting_no_row():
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
    return ResumeClaim(resume_id=resume_id, leased_until=leased_until, attempt=attempt)


async def load_claimed_resume_file(session: AsyncSession, claim: ResumeClaim) -> ResumeFile | None:
    result = await session.execute(select(*_FILE).where(*_held_by(claim)))
    row = result.one_or_none()
    return None if row is None else _stored(ResumeFile, row, claim.resume_id)


async def finish_resume_reading(
    session: AsyncSession, claim: ResumeClaim, reading: ResumeReading
) -> bool:
    return await _write_claimed(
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


async def fail_resume_reading(
    session: AsyncSession, claim: ResumeClaim, failure: ResumeFailure
) -> bool:
    return await _write_claimed(
        session,
        claim,
        {"failure": failure.value, "next_reading_at": None, "unfinished_claims": 0},
    )


async def wait_to_read_resume(
    session: AsyncSession, claim: ResumeClaim, delay_seconds: float
) -> bool:
    return await _write_claimed(
        session,
        claim,
        {
            "next_reading_at": _from_now(delay_seconds),
            "unfinished_claims": ResumeRecord.unfinished_claims - 1,
        },
    )


async def put_back_failed_resume_reading(
    session: AsyncSession, claim: ResumeClaim, delay_seconds: float
) -> bool:
    return await _write_claimed(session, claim, {"next_reading_at": _from_now(delay_seconds)})


def _from_now(seconds: float) -> ColumnElement[datetime]:
    return func.clock_timestamp(type_=DateTime(timezone=True)) + timedelta(seconds=seconds)


def _held_by(claim: ResumeClaim) -> tuple[ColumnElement[bool], ...]:
    # The lease end identifies the claim: a newer claim has another one.
    return (ResumeRecord.id == claim.resume_id, ResumeRecord.leased_until == claim.leased_until)


async def _write_claimed(
    session: AsyncSession, claim: ResumeClaim, changes: dict[str, object]
) -> bool:
    with _quoting_no_row():
        written = await session.scalar(
            update(ResumeRecord)
            .where(*_held_by(claim))
            .values(**changes, leased_until=None)
            .returning(ResumeRecord.id)
        )
    return written is not None


@contextmanager
def _quoting_no_row() -> Generator[None]:
    # Postgres puts the refused row or JSON into its message, which hide_parameters leaves in.
    try:
        yield
    except (exc.IntegrityError, exc.DataError) as error:
        raise ResumeWriteError(type(error.orig).__name__) from None


def _stored[ModelT: BaseModel](model: type[ModelT], row: object, sought_id: UUID) -> ModelT:
    try:
        return model.model_validate(row)
    except ValidationError:
        raise UnreadableResumeError(sought_id) from None
