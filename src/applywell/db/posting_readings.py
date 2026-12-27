from collections.abc import Sequence
from datetime import timedelta
from uuid import UUID

from sqlalchemy import DateTime, Uuid, any_, exists, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.clock import from_now
from applywell.db.models import JobPostingRecord, PostingReadingRecord
from applywell.schemas.requirements import (
    PostingClaim,
    PostingReadingFailure,
    PostingRequirements,
)

_READING = PostingReadingRecord
_DAY = timedelta(days=1)


async def is_waiting_for_ai(session: AsyncSession) -> bool:
    """Whether the AI refused to serve a short time ago: no other posting would fare better."""
    waiting = exists().where(
        _READING.waits_for_ai, _READING.next_reading_at > func.clock_timestamp()
    )
    return (await session.execute(select(waiting))).scalar_one()


async def count_readings_of_last_day(session: AsyncSession) -> int:
    query = (
        select(func.count())
        .select_from(_READING)
        .where(_READING.started_at > func.clock_timestamp() - _DAY)
    )
    return (await session.execute(query)).scalar_one()


async def unread_postings(
    session: AsyncSession, posting_ids: Sequence[UUID], limit: int
) -> tuple[UUID, ...]:
    """The first of these, in their order, that have a text still to be read. One for each text."""
    result = await session.execute(
        select(JobPostingRecord.id, JobPostingRecord.text_key)
        .outerjoin(_READING, _READING.text_key == JobPostingRecord.text_key)
        .where(
            JobPostingRecord.id == any_(literal(list(posting_ids), ARRAY(Uuid))),
            or_(_READING.text_key.is_(None), _READING.next_reading_at <= func.clock_timestamp()),
        )
    )
    text_of = {row.id: row.text_key for row in result}
    first_with: dict[str, UUID] = {}
    for posting_id in posting_ids:
        if posting_id in text_of:
            first_with.setdefault(text_of[posting_id], posting_id)
    return tuple(first_with.values())[:limit]


async def read_requirements(
    session: AsyncSession, posting_ids: Sequence[UUID]
) -> dict[UUID, PostingRequirements]:
    """Only for the postings whose text has been read."""
    result = await session.execute(
        select(JobPostingRecord.id, _READING.requirements)
        .join(_READING, _READING.text_key == JobPostingRecord.text_key)
        .where(
            JobPostingRecord.id == any_(literal(list(posting_ids), ARRAY(Uuid))),
            _READING.read_at.is_not(None),
        )
    )
    return {row.id: PostingRequirements.model_validate(row.requirements) for row in result}


async def claim_posting_reading(
    session: AsyncSession, posting_id: UUID, lease_seconds: float
) -> PostingClaim | None:
    found = await session.execute(
        select(
            JobPostingRecord.text_key, JobPostingRecord.title, JobPostingRecord.description
        ).where(JobPostingRecord.id == posting_id, JobPostingRecord.closed_at.is_(None))
    )
    posting = found.one_or_none()
    if posting is None or await is_waiting_for_ai(session):
        return None
    # now() and not clock_timestamp(): both columns have to get the very same time.
    lease_end = func.now(type_=DateTime(timezone=True)) + timedelta(seconds=lease_seconds)
    claimed = {
        "started_at": func.now(),
        "next_reading_at": lease_end,
        "leased_until": lease_end,
        "waits_for_ai": False,
    }
    result = await session.execute(
        insert(_READING)
        .values(text_key=posting.text_key, unfinished_claims=1, **claimed)
        .on_conflict_do_update(
            index_elements=[_READING.text_key],
            set_=claimed | {"unfinished_claims": _READING.unfinished_claims + 1},
            where=_READING.next_reading_at <= func.clock_timestamp(),
        )
        .returning(_READING.leased_until, _READING.unfinished_claims)
    )
    row = result.one_or_none()
    if row is None:
        return None
    leased_until, attempt = row
    return PostingClaim(
        posting_id=posting_id,
        text_key=posting.text_key,
        title=posting.title,
        description=posting.description,
        leased_until=leased_until,
        attempt=attempt,
    )


async def finish_posting_reading(
    session: AsyncSession, claim: PostingClaim, requirements: PostingRequirements
) -> None:
    await _end_claim(
        session,
        claim,
        read_at=func.now(),
        requirements=requirements.model_dump(mode="json"),
        next_reading_at=None,
        unfinished_claims=0,
    )


async def fail_posting_reading(
    session: AsyncSession, claim: PostingClaim, failure: PostingReadingFailure
) -> None:
    await _end_claim(
        session, claim, failure=failure.value, next_reading_at=None, unfinished_claims=0
    )


async def put_back_failed_posting_reading(
    session: AsyncSession, claim: PostingClaim, delay_seconds: float
) -> None:
    await _end_claim(session, claim, next_reading_at=from_now(delay_seconds))


async def wait_for_ai(session: AsyncSession, claim: PostingClaim, delay_seconds: float) -> None:
    """Holds back every posting, and costs this one no attempt."""
    await _end_claim(
        session,
        claim,
        next_reading_at=from_now(delay_seconds),
        waits_for_ai=True,
        unfinished_claims=_READING.unfinished_claims - 1,
    )


async def _end_claim(session: AsyncSession, claim: PostingClaim, **outcome: object) -> None:
    """Writes nothing when a newer claim, known by its other lease end, has taken over."""
    await session.execute(
        update(_READING)
        .where(_READING.text_key == claim.text_key, _READING.leased_until == claim.leased_until)
        .values(leased_until=None, **outcome)
    )
