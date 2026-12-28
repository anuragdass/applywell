from datetime import timedelta
from uuid import UUID

from sqlalchemy import ColumnElement, and_, exists, func, select, true, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, aliased

from applywell.db.accounts import require_account
from applywell.db.applications import basis_key, is_due, read_answers
from applywell.db.clock import from_now, lease_until
from applywell.db.events import publish_event
from applywell.db.job_decisions import wants_to_apply
from applywell.db.models import (
    ApplicationFormRecord,
    ApplicationRecord,
    JobBoardRecord,
    JobDecisionRecord,
    JobPostingRecord,
    ResumeRecord,
    SubmissionRecord,
)
from applywell.db.profile_facts import list_confirmed_facts
from applywell.schemas.applications import WantedJob
from applywell.schemas.events import ApplicationsChanged
from applywell.schemas.submission_states import BEGUN_STATES, SendingOutcome, Stop
from applywell.schemas.submissions import SentAnswers, SubmissionBasis, SubmissionClaim

_SUBMISSION = SubmissionRecord
_APPLICATION = ApplicationRecord
_LIMIT_PERIOD = timedelta(days=1)


async def approve(session: AsyncSession, job: WantedJob) -> bool:
    """False when there is nothing that can be approved as it stands."""
    ready = await session.scalar(
        select(_APPLICATION.id)
        .where(_APPLICATION.account_id == job.account_id, _APPLICATION.posting_id == job.posting_id)
        .where(_can_be_sent())
        .with_for_update()
    )
    if ready is None:
        return False
    fresh = {
        "state": "approved",
        "next_step_at": func.now(),
        "leased_until": None,
        "unfinished_claims": 0,
        "stop": None,
        "approved_at": func.now(),
    }
    approved = await session.scalar(
        insert(_SUBMISSION)
        .values(account_id=job.account_id, posting_id=job.posting_id, **fresh)
        .on_conflict_do_update(
            index_elements=[_SUBMISSION.account_id, _SUBMISSION.posting_id],
            set_=fresh,
            where=_SUBMISSION.state == "stopped",
        )
        .returning(_SUBMISSION.id)
    )
    if approved is None:
        return False
    await publish_event(session, job.account_id, ApplicationsChanged())
    return True


async def submissions_to_send(
    session: AsyncSession, *, limit: int, per_day: int
) -> tuple[UUID, ...]:
    due = await session.scalars(
        select(_SUBMISSION.id)
        .where(
            _SUBMISSION.next_step_at <= func.now(),
            _still_wanted(),
            _begun_today(_SUBMISSION.account_id) < per_day,
        )
        .order_by(_SUBMISSION.approved_at, _SUBMISSION.id)
        .limit(limit)
    )
    return tuple(due)


async def claim_submission(
    session: AsyncSession, submission_id: UUID, *, lease_seconds: float, per_day: int
) -> SubmissionClaim | None:
    lease_end = lease_until(lease_seconds)
    claimed = await session.execute(
        update(_SUBMISSION)
        .where(
            _SUBMISSION.id == submission_id,
            _SUBMISSION.next_step_at <= func.clock_timestamp(),
            _still_wanted(),
            _begun_today(_SUBMISSION.account_id) < per_day,
        )
        .values(
            next_step_at=lease_end,
            leased_until=lease_end,
            unfinished_claims=_SUBMISSION.unfinished_claims + 1,
        )
        .returning(
            _SUBMISSION.id.label("submission_id"),
            _SUBMISSION.account_id,
            _SUBMISSION.posting_id,
            _SUBMISSION.leased_until,
            _SUBMISSION.unfinished_claims.label("attempt"),
        )
    )
    row = claimed.mappings().one_or_none()
    return None if row is None else SubmissionClaim.model_validate(row)


async def load_submission(session: AsyncSession, claim: SubmissionClaim) -> SubmissionBasis | None:
    """None when the approval was withdrawn meanwhile, or its answers are out of date."""
    found = await session.execute(
        select(
            _APPLICATION.id,
            JobBoardRecord.name.label("board"),
            JobPostingRecord.external_id.label("job_id"),
            ApplicationFormRecord.form,
            ResumeRecord.file_name,
            ResumeRecord.format,
            ResumeRecord.content,
        )
        .select_from(_SUBMISSION)
        .join(
            _APPLICATION,
            and_(
                _APPLICATION.account_id == _SUBMISSION.account_id,
                _APPLICATION.posting_id == _SUBMISSION.posting_id,
            ),
        )
        .join(JobPostingRecord, JobPostingRecord.id == _SUBMISSION.posting_id)
        .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
        .join(ApplicationFormRecord, ApplicationFormRecord.posting_id == JobPostingRecord.id)
        .outerjoin(ResumeRecord, ResumeRecord.account_id == _SUBMISSION.account_id)
        .where(_is_held(claim), _can_be_sent())
    )
    row = found.mappings().one_or_none()
    if row is None:
        return None
    resume = {name: row[name] for name in ("file_name", "format", "content")}
    return SubmissionBasis.model_validate(
        {
            "board": row["board"],
            "job_id": row["job_id"],
            "form": row["form"],
            "settled": await read_answers(session, row["id"]),
            "facts": await list_confirmed_facts(session, claim.account_id),
            "resume": resume if row["content"] is not None else None,
        }
    )


async def begin_sending(
    session: AsyncSession, claim: SubmissionClaim, sent: SentAnswers, *, per_day: int
) -> bool:
    """Recorded before the click that sends, and only once. False means: do not click."""
    await require_account(session, claim.account_id, one_at_a_time=True)
    # Held, so that neither the answers nor the yes can change until this is recorded.
    unchanged = await session.scalar(
        select(_APPLICATION.id)
        .where(
            _APPLICATION.account_id == claim.account_id,
            _APPLICATION.posting_id == claim.posting_id,
            _can_be_sent(),
        )
        .with_for_update()
    )
    if unchanged is None:
        return False
    begun = await session.scalar(
        update(_SUBMISSION)
        .where(
            _is_held(claim),
            _still_wanted(),
            ~_applied_to_a_copy(claim),
            _begun_today(_SUBMISSION.account_id) < per_day,
        )
        .values(
            state="sending",
            next_step_at=None,
            leased_until=None,
            unfinished_claims=0,
            begun_at=func.now(),
            sent=sent.model_dump(mode="json"),
        )
        .returning(_SUBMISSION.id)
    )
    if begun is None:
        return False
    await publish_event(session, claim.account_id, ApplicationsChanged())
    return True


async def end_sending(
    session: AsyncSession, claim: SubmissionClaim, outcome: SendingOutcome | Stop
) -> None:
    stop = outcome if isinstance(outcome, Stop) else None
    ended = await session.scalar(
        update(_SUBMISSION)
        .where(_SUBMISSION.id == claim.submission_id, _SUBMISSION.state == "sending")
        .values(
            state="stopped" if stop else outcome,
            stop=stop and stop.model_dump(mode="json"),
            ended_at=func.now(),
        )
        .returning(_SUBMISSION.id)
    )
    if ended is not None:
        await publish_event(session, claim.account_id, ApplicationsChanged())


async def stop_submission(session: AsyncSession, claim: SubmissionClaim, stop: Stop) -> None:
    """Before anything was sent."""
    stopped = await session.scalar(
        update(_SUBMISSION)
        .where(_is_held(claim))
        .values(
            state="stopped",
            stop=stop.model_dump(mode="json"),
            next_step_at=None,
            leased_until=None,
            unfinished_claims=0,
            ended_at=func.now(),
        )
        .returning(_SUBMISSION.id)
    )
    if stopped is not None:
        await publish_event(session, claim.account_id, ApplicationsChanged())


async def put_back_submission(
    session: AsyncSession, claim: SubmissionClaim, delay_seconds: float, *, counts: bool = True
) -> None:
    """Not counted when nothing went wrong with this application."""
    finished = 0 if counts else 1
    await session.execute(
        update(_SUBMISSION)
        .where(_is_held(claim))
        .values(
            next_step_at=from_now(delay_seconds),
            leased_until=None,
            unfinished_claims=_SUBMISSION.unfinished_claims - finished,
        )
    )


async def end_interrupted_sendings(session: AsyncSession, after_seconds: float) -> None:
    """Whether the employer got them is not known, so they are never sent again."""
    ended = await session.scalars(
        update(_SUBMISSION)
        .where(_SUBMISSION.state == "sending", _SUBMISSION.begun_at <= from_now(-after_seconds))
        .values(state="unconfirmed", ended_at=func.now())
        .returning(_SUBMISSION.account_id)
    )
    for account_id in set(ended):
        await publish_event(session, account_id, ApplicationsChanged())


def _is_held(claim: SubmissionClaim) -> ColumnElement[bool]:
    return and_(
        _SUBMISSION.id == claim.submission_id, _SUBMISSION.leased_until == claim.leased_until
    )


def _can_be_sent() -> ColumnElement[bool]:
    """Every question is settled, from the profile as it is now."""
    return and_(
        _APPLICATION.state == "ready", is_due(basis_key(_APPLICATION.account_id)).is_not(true())
    )


def _still_wanted() -> ColumnElement[bool]:
    return exists().where(
        JobDecisionRecord.account_id == _SUBMISSION.account_id,
        JobDecisionRecord.posting_id == _SUBMISSION.posting_id,
        JobPostingRecord.id == JobDecisionRecord.posting_id,
        wants_to_apply(),
    )


def _begun_today(account_id: InstrumentedAttribute[UUID]) -> ColumnElement[int]:
    other = aliased(SubmissionRecord)
    return (
        select(func.count())
        .where(other.account_id == account_id, other.begun_at > func.now() - _LIMIT_PERIOD)
        .scalar_subquery()
    )


def _applied_to_a_copy(claim: SubmissionClaim) -> ColumnElement[bool]:
    other = aliased(SubmissionRecord)
    copy, own = aliased(JobPostingRecord), aliased(JobPostingRecord)
    return exists().where(
        own.id == claim.posting_id,
        copy.same_job_id == own.same_job_id,
        other.posting_id == copy.id,
        other.account_id == claim.account_id,
        other.id != claim.submission_id,
        other.state.in_(BEGUN_STATES),
    )
