from datetime import timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import ColumnElement, and_, delete, exists, func, or_, select, true, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, aliased

from applywell.db.accounts import require_account
from applywell.db.applications import basis_key, is_due, read_answers
from applywell.db.clock import from_now, lease_until
from applywell.db.events import publish_event
from applywell.db.fitted_resumes import find_fitted_resume
from applywell.db.job_decisions import wants_to_apply
from applywell.db.models import (
    AccountRecord,
    ApplicationFormRecord,
    ApplicationRecord,
    AutopilotRecord,
    JobBoardRecord,
    JobDecisionRecord,
    JobPostingRecord,
    ResumeRecord,
    SubmissionRecord,
)
from applywell.db.profile_facts import list_confirmed_facts
from applywell.db.submission_guard import lock_applications
from applywell.schemas.applications import WantedJob
from applywell.schemas.events import ApplicationsChanged
from applywell.schemas.submission_states import (
    BEGUN_STATES,
    SENT_OUT_STATES,
    SendingOutcome,
    Stop,
)
from applywell.schemas.submissions import SentAnswers, SubmissionBasis, SubmissionClaim

_SUBMISSION = SubmissionRecord
_APPLICATION = ApplicationRecord
_LIMIT_PERIOD = timedelta(days=1)


async def approve(
    session: AsyncSession, job: WantedJob, *, attended: bool = False, by_agent: bool = False
) -> bool:
    """False when there is nothing that can be approved as it stands."""
    ready = await session.scalar(
        select(_APPLICATION.id)
        .where(_APPLICATION.account_id == job.account_id, _APPLICATION.posting_id == job.posting_id)
        .where(_can_be_sent())
        .with_for_update()
    )
    if ready is None:
        return False
    if not by_agent:
        await hold_back(session, job, held=False)
    fresh = {
        "state": "approved",
        "next_step_at": func.now(),
        "leased_until": None,
        "unfinished_claims": 0,
        "stop": None,
        "attended": attended,
        "by_agent": by_agent,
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
    await session.execute(
        update(_APPLICATION).where(_APPLICATION.id == ready).values(approval_ended=False)
    )
    await publish_event(session, job.account_id, ApplicationsChanged())
    return True


async def take_back(
    session: AsyncSession, job: WantedJob, state: Literal["approved", "by_hand"]
) -> bool:
    """An approval only until the sending has begun, which then goes on."""
    await hold_back(session, job, held=True)
    removed = await session.scalar(
        delete(_SUBMISSION)
        .where(
            _SUBMISSION.account_id == job.account_id,
            _SUBMISSION.posting_id == job.posting_id,
            _SUBMISSION.state == state,
        )
        .returning(_SUBMISSION.id)
    )
    if removed is None:
        return False
    await publish_event(session, job.account_id, ApplicationsChanged())
    return True


async def withdraw_approvals(session: AsyncSession, *which: ColumnElement[bool]) -> bool:
    """What was approved waits for the person from then on. False when there was nothing."""
    approved = and_(_SUBMISSION.state == "approved", *which)
    its_approval = exists().where(
        _SUBMISSION.account_id == _APPLICATION.account_id,
        _SUBMISSION.posting_id == _APPLICATION.posting_id,
        approved,
    )
    await session.execute(update(_APPLICATION).where(its_approval).values(held_back=True))
    withdrawn = await session.scalars(delete(_SUBMISSION).where(approved).returning(_SUBMISSION.id))
    return bool(withdrawn.all())


async def hold_back(session: AsyncSession, job: WantedJob, *, held: bool) -> None:
    """Whether it waits for the person although autopilot is on."""
    await session.execute(
        update(_APPLICATION)
        .where(_APPLICATION.account_id == job.account_id, _APPLICATION.posting_id == job.posting_id)
        .values(held_back=held)
    )


async def leave_to_the_person(session: AsyncSession, job: WantedJob) -> bool:
    """True when it did not wait for them before."""
    left = await session.scalar(
        update(_APPLICATION)
        .where(
            _APPLICATION.account_id == job.account_id,
            _APPLICATION.posting_id == job.posting_id,
            ~_APPLICATION.held_back,
        )
        .values(held_back=True)
        .returning(_APPLICATION.id)
    )
    return left is not None


async def settle_unconfirmed(session: AsyncSession, job: WantedJob, *, arrived: bool) -> bool:
    """Only the person can find out what became of it."""
    await _lock_application(session, job)
    stop = None if arrived else Stop(reason="not_arrived").model_dump(mode="json")
    settled = await session.scalar(
        update(_SUBMISSION)
        .where(
            _SUBMISSION.account_id == job.account_id,
            _SUBMISSION.posting_id == job.posting_id,
            _SUBMISSION.state == "unconfirmed",
        )
        .values(state="sent" if arrived else "stopped", stop=stop)
        .returning(_SUBMISSION.id)
    )
    if settled is None:
        return False
    await publish_event(session, job.account_id, ApplicationsChanged())
    return True


async def record_applied_by_hand(session: AsyncSession, job: WantedJob) -> bool:
    """From then on it counts as applied to, so that no second application is sent. Whoever calls it
    holds the account and the decision."""
    await _lock_application(session, job)
    done = {"state": "by_hand", "stop": None, "ended_at": func.now(), "by_agent": False}
    recorded = await session.scalar(
        insert(_SUBMISSION)
        .values(account_id=job.account_id, posting_id=job.posting_id, **done)
        .on_conflict_do_update(
            index_elements=[_SUBMISSION.account_id, _SUBMISSION.posting_id],
            set_=done,
            where=_SUBMISSION.state == "stopped",
        )
        .returning(_SUBMISSION.id)
    )
    if recorded is None:
        return False
    await publish_event(session, job.account_id, ApplicationsChanged())
    return True


async def find_attended(session: AsyncSession, job: WantedJob) -> UUID | None:
    return await session.scalar(
        select(_SUBMISSION.id).where(
            _SUBMISSION.account_id == job.account_id,
            _SUBMISSION.posting_id == job.posting_id,
            _SUBMISSION.attended,
            _SUBMISSION.state.in_(("approved", "sending")),
        )
    )


async def find_what_was_sent(session: AsyncSession, job: WantedJob) -> SentAnswers | None:
    sent = await session.scalar(
        select(_SUBMISSION.sent).where(
            _SUBMISSION.account_id == job.account_id,
            _SUBMISSION.posting_id == job.posting_id,
            _SUBMISSION.state.in_(SENT_OUT_STATES),
        )
    )
    return None if sent is None else SentAnswers.model_validate(sent)


async def submissions_to_send(
    session: AsyncSession, *, limit: int, per_day: int
) -> tuple[UUID, ...]:
    due = await session.scalars(
        select(_SUBMISSION.id)
        .where(
            _SUBMISSION.next_step_at <= func.now(),
            _may_be_sent(per_day),
        )
        # Somebody sits and waits for those that are attended.
        .order_by(_SUBMISSION.attended.desc(), _SUBMISSION.approved_at, _SUBMISSION.id)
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
            _may_be_sent(per_day),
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
            _SUBMISSION.attended,
        )
    )
    row = claimed.mappings().one_or_none()
    return None if row is None else SubmissionClaim.model_validate(row)


async def load_submission(session: AsyncSession, claim: SubmissionClaim) -> SubmissionBasis | None:
    """None when the approval was withdrawn meanwhile, or its answers are out of date."""
    found = await session.execute(
        select(
            _APPLICATION.id,
            JobBoardRecord.platform,
            JobBoardRecord.name,
            JobBoardRecord.region,
            JobPostingRecord.external_id.label("job_id"),
            ApplicationFormRecord.form,
            ResumeRecord.file_name,
            ResumeRecord.format,
            ResumeRecord.content,
            AccountRecord.email,
        )
        .select_from(_SUBMISSION)
        .join(
            _APPLICATION,
            and_(
                _APPLICATION.account_id == _SUBMISSION.account_id,
                _APPLICATION.posting_id == _SUBMISSION.posting_id,
            ),
        )
        .join(AccountRecord, AccountRecord.id == _SUBMISSION.account_id)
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
    fitted = await find_fitted_resume(session, row["id"])
    return SubmissionBasis.model_validate(
        {
            "board": {name: row[name] for name in ("platform", "name", "region")},
            "job_id": row["job_id"],
            "form": row["form"],
            "settled": await read_answers(session, row["id"]),
            "facts": await list_confirmed_facts(session, claim.account_id),
            "resume": resume if row["content"] is not None else None,
            "email": row["email"],
            "tailoring": fitted.tailoring if fitted and fitted.state == "in_use" else None,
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
            _may_be_sent(per_day),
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


async def reopen_sending(session: AsyncSession, claim: SubmissionClaim) -> bool:
    """After a refusal that is certain, while the page is still open under the same claim."""
    await _lock_application(session, claim)
    reopened = await session.scalar(
        update(_SUBMISSION)
        .where(
            _SUBMISSION.id == claim.submission_id,
            _SUBMISSION.state == "sending",
            claim.leased_until > func.clock_timestamp(),
        )
        .values(
            state="approved",
            next_step_at=claim.leased_until,
            leased_until=claim.leased_until,
            unfinished_claims=claim.attempt,
        )
        .returning(_SUBMISSION.id)
    )
    if reopened is None:
        return False
    await publish_event(session, claim.account_id, ApplicationsChanged())
    return True


async def end_sending(
    session: AsyncSession, claim: SubmissionClaim, outcome: SendingOutcome | Stop
) -> bool:
    """False when it had not begun, or has ended already."""
    await _lock_application(session, claim)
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
    if ended is None:
        return False
    await publish_event(session, claim.account_id, ApplicationsChanged())
    return True


async def stop_submission(session: AsyncSession, claim: SubmissionClaim, stop: Stop) -> bool:
    """Before anything was sent. False when this claim no longer holds."""
    await _lock_application(session, claim)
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
    if stopped is None:
        return False
    await publish_event(session, claim.account_id, ApplicationsChanged())
    return True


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


async def end_interrupted_sendings(session: AsyncSession, after_seconds: float) -> set[UUID]:
    """Whether the employer got them is not known, so they are never sent again. The accounts whose
    applications they are."""
    ended = await session.scalars(
        update(_SUBMISSION)
        .where(_SUBMISSION.state == "sending", _SUBMISSION.begun_at <= from_now(-after_seconds))
        .values(state="unconfirmed", ended_at=func.now())
        .returning(_SUBMISSION.account_id)
    )
    accounts = set(ended)
    for account_id in accounts:
        await publish_event(session, account_id, ApplicationsChanged())
    return accounts


async def _lock_application(session: AsyncSession, job: WantedJob | SubmissionClaim) -> None:
    await lock_applications(
        session,
        _APPLICATION.account_id == job.account_id,
        _APPLICATION.posting_id == job.posting_id,
    )


def _is_held(claim: SubmissionClaim) -> ColumnElement[bool]:
    return and_(
        _SUBMISSION.id == claim.submission_id, _SUBMISSION.leased_until == claim.leased_until
    )


def _can_be_sent() -> ColumnElement[bool]:
    """Every question is settled, from the profile as it is now."""
    return and_(
        _APPLICATION.state == "ready", is_due(basis_key(_APPLICATION.account_id)).is_not(true())
    )


def _may_be_sent(per_day: int) -> ColumnElement[bool]:
    begun = _begun_today(_SUBMISSION.account_id)
    # Missing while autopilot is off, and then nothing is below it.
    of_autopilot = (
        select(AutopilotRecord.per_day)
        .where(AutopilotRecord.account_id == _SUBMISSION.account_id, AutopilotRecord.turned_on)
        .scalar_subquery()
    )
    in_time = and_(begun < per_day, or_(~_SUBMISSION.by_agent, begun < of_autopilot))
    return and_(_still_wanted(), ~_applied_to_a_copy(), or_(_SUBMISSION.attended, in_time))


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


def _applied_to_a_copy() -> ColumnElement[bool]:
    other = aliased(SubmissionRecord)
    copy, own = aliased(JobPostingRecord), aliased(JobPostingRecord)
    return exists().where(
        own.id == _SUBMISSION.posting_id,
        copy.same_job_id == own.same_job_id,
        other.posting_id == copy.id,
        other.account_id == _SUBMISSION.account_id,
        other.id != _SUBMISSION.id,
        other.state.in_(BEGUN_STATES),
    )
