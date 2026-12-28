from collections.abc import Sequence

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.clock import from_now, lease_until
from applywell.db.events import publish_event
from applywell.db.models import InterviewRecord, JobPostingRecord
from applywell.db.posting_readings import read_requirements
from applywell.db.profile_facts import list_confirmed_facts
from applywell.schemas.applications import WantedJob
from applywell.schemas.events import ApplicationsChanged
from applywell.schemas.interviews import (
    Interview,
    InterviewBasis,
    InterviewClaim,
    InterviewQuestion,
)

_INTERVIEW = InterviewRecord


async def find_interview(session: AsyncSession, job: WantedJob) -> Interview | None:
    record = await session.get(_INTERVIEW, (job.account_id, job.posting_id))
    if record is None:
        return None
    return Interview.model_validate({"state": record.state, "questions": record.questions or ()})


async def ask_for_interview(session: AsyncSession, job: WantedJob) -> None:
    """One that is being prepared already goes on."""
    asked = {"state": "asked", "next_step_at": func.now(), "questions": None}
    await session.execute(
        insert(_INTERVIEW)
        .values(account_id=job.account_id, posting_id=job.posting_id, **asked)
        .on_conflict_do_update(
            index_elements=[_INTERVIEW.account_id, _INTERVIEW.posting_id],
            set_=asked,
            where=_INTERVIEW.state != "asked",
        )
    )
    await publish_event(session, job.account_id, ApplicationsChanged())


async def interviews_to_prepare(session: AsyncSession, limit: int) -> tuple[WantedJob, ...]:
    due = await session.execute(
        select(_INTERVIEW.account_id, _INTERVIEW.posting_id)
        .where(_INTERVIEW.next_step_at <= func.now())
        .order_by(_INTERVIEW.next_step_at, _INTERVIEW.posting_id)
        .limit(limit)
    )
    return tuple(WantedJob.model_validate(row) for row in due.mappings())


async def claim_interview(
    session: AsyncSession, job: WantedJob, lease_seconds: float
) -> InterviewClaim | None:
    lease_end = lease_until(lease_seconds)
    claimed = await session.execute(
        update(_INTERVIEW)
        .where(
            _INTERVIEW.account_id == job.account_id,
            _INTERVIEW.posting_id == job.posting_id,
            _INTERVIEW.next_step_at <= func.clock_timestamp(),
        )
        .values(
            next_step_at=lease_end,
            leased_until=lease_end,
            unfinished_claims=_INTERVIEW.unfinished_claims + 1,
        )
        .returning(
            _INTERVIEW.account_id,
            _INTERVIEW.posting_id,
            _INTERVIEW.leased_until,
            _INTERVIEW.unfinished_claims.label("attempt"),
        )
    )
    row = claimed.mappings().one_or_none()
    return None if row is None else InterviewClaim.model_validate(row)


async def load_interview_basis(session: AsyncSession, claim: InterviewClaim) -> InterviewBasis:
    title = await session.scalar(
        select(JobPostingRecord.title).where(JobPostingRecord.id == claim.posting_id)
    )
    asked = await read_requirements(session, [claim.posting_id])
    return InterviewBasis.model_validate(
        {
            "title": title,
            "asked": asked.get(claim.posting_id),
            "facts": await list_confirmed_facts(session, claim.account_id),
        }
    )


async def finish_interview(
    session: AsyncSession, claim: InterviewClaim, questions: Sequence[InterviewQuestion]
) -> None:
    """Without questions it could not be made, and the person can ask again."""
    kept = await _end_claim(
        session,
        claim,
        state="ready" if questions else "not_made",
        questions=[one.model_dump(mode="json") for one in questions] or None,
        next_step_at=None,
        unfinished_claims=0,
    )
    if kept:
        await publish_event(session, claim.account_id, ApplicationsChanged())


async def put_back_interview(
    session: AsyncSession, claim: InterviewClaim, delay_seconds: float, *, counts: bool
) -> None:
    """Not counted when the AI could not serve."""
    finished = 0 if counts else 1
    await _end_claim(
        session,
        claim,
        next_step_at=from_now(delay_seconds),
        unfinished_claims=_INTERVIEW.unfinished_claims - finished,
    )


async def _end_claim(session: AsyncSession, claim: InterviewClaim, **outcome: object) -> bool:
    """Writes nothing when a newer claim, known by its other lease end, has taken over."""
    ended = await session.scalar(
        update(_INTERVIEW)
        .where(
            _INTERVIEW.account_id == claim.account_id,
            _INTERVIEW.posting_id == claim.posting_id,
            _INTERVIEW.leased_until == claim.leased_until,
        )
        .values(leased_until=None, **outcome)
        .returning(_INTERVIEW.posting_id)
    )
    return ended is not None
