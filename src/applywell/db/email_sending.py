"""An approved email to a recruiter on its way. What has begun to leave is never sent again."""

from datetime import timedelta
from uuid import UUID

from sqlalchemy import ColumnElement, and_, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from applywell.db.accounts import require_account
from applywell.db.clock import from_now
from applywell.db.events import publish_event
from applywell.db.models import AgentStateRecord, ConnectedMailboxRecord, RecruiterEmailRecord
from applywell.db.recruiter_emails import claim_email, has_arrived, is_held
from applywell.schemas.applications import WantedJob
from applywell.schemas.events import ApplicationsChanged
from applywell.schemas.recruiter_emails import EmailClaim, EmailProblem, SendingEnd, SendingPace

_EMAIL = RecruiterEmailRecord
_MAILBOX = ConnectedMailboxRecord


async def emails_to_send(
    session: AsyncSession, *, limit: int, pace: SendingPace
) -> tuple[WantedJob, ...]:
    """One for each person, since the next has to wait for its turn anyway."""
    due = (
        select(_EMAIL.account_id, _EMAIL.posting_id, _EMAIL.next_step_at)
        .ext(distinct_on(_EMAIL.account_id))
        .where(_EMAIL.next_step_at <= func.now(), _may_be_sent(pace))
        .order_by(_EMAIL.account_id, _EMAIL.next_step_at, _EMAIL.posting_id)
        .subquery()
    )
    found = await session.execute(
        select(due.c.account_id, due.c.posting_id).order_by(due.c.next_step_at).limit(limit)
    )
    return tuple(WantedJob.model_validate(row) for row in found.mappings())


async def claim_email_to_send(
    session: AsyncSession, job: WantedJob, *, lease_seconds: float, pace: SendingPace
) -> EmailClaim | None:
    return await claim_email(session, job, lease_seconds, _may_be_sent(pace))


async def is_still_approved(session: AsyncSession, claim: EmailClaim, key: str | None) -> bool:
    found = await session.scalar(
        select(_EMAIL.posting_id).where(is_held(claim), _EMAIL.approved_key == key)
    )
    return found is not None


async def begin_email(
    session: AsyncSession, claim: EmailClaim, key: str, *, pace: SendingPace
) -> bool:
    """Recorded before the mail server gets it, and only once. False means: do not send."""
    await require_account(session, claim.account_id, one_at_a_time=True)
    begun = await session.scalar(
        update(_EMAIL)
        .where(is_held(claim), _EMAIL.approved_key == key, _may_be_sent(pace))
        .values(
            state="sending",
            next_step_at=None,
            leased_until=None,
            unfinished_claims=0,
            approved_key=None,
            begun_at=func.now(),
        )
        .returning(_EMAIL.posting_id)
    )
    if begun is None:
        return False
    await publish_event(session, claim.account_id, ApplicationsChanged())
    return True


async def end_email(session: AsyncSession, claim: EmailClaim, end: SendingEnd) -> None:
    await _end(session, claim, {"state": end, "ended_at": func.now()})


async def end_refused_email(
    session: AsyncSession, claim: EmailClaim, problem: EmailProblem
) -> None:
    """The mail server said for certain that it did not take it."""
    await _end(session, claim, {"state": "not_sent", "problem": problem, "ended_at": func.now()})


async def reopen_email(
    session: AsyncSession, claim: EmailClaim, key: str, delay_seconds: float
) -> bool:
    """After the mail server refused it for the moment. False when it waits for the person instead,
    since the mailbox or the agent's leave to send was taken away meanwhile."""
    if not await _may_go_on(session, claim):
        await _end(session, claim, {"state": "to_check", "by_agent": False})
        return False
    again = {
        "state": "approved",
        "approved_key": key,
        "next_step_at": from_now(delay_seconds),
        "unfinished_claims": claim.attempt,
    }
    await _end(session, claim, again)
    return True


async def _may_go_on(session: AsyncSession, claim: EmailClaim) -> bool:
    """Held until the end of the transaction, so that taking it away sees what is approved."""
    allowed = await session.scalar(
        select(_MAILBOX.account_id)
        .join(_EMAIL, _EMAIL.account_id == _MAILBOX.account_id)
        .where(
            _EMAIL.account_id == claim.account_id,
            _EMAIL.posting_id == claim.posting_id,
            _MAILBOX.connected_at <= _EMAIL.begun_at,
            or_(~_EMAIL.by_agent, _MAILBOX.sends_automatically),
        )
        .with_for_update(of=_MAILBOX)
    )
    return allowed is not None


async def stop_approved_emails(
    session: AsyncSession, account_id: UUID, problem: EmailProblem
) -> None:
    """All of them, when the mailbox lets nobody in: each further try could lock it."""
    stopped = await session.scalars(
        update(_EMAIL)
        .where(_EMAIL.account_id == account_id, _EMAIL.state == "approved")
        .values(
            state="not_sent",
            problem=problem,
            approved_key=None,
            next_step_at=None,
            leased_until=None,
            unfinished_claims=0,
            ended_at=func.now(),
        )
        .returning(_EMAIL.posting_id)
    )
    if stopped.all():
        await publish_event(session, account_id, ApplicationsChanged())


async def end_interrupted_emails(session: AsyncSession, after_seconds: float) -> set[UUID]:
    """Whether they left is not known, so they are never sent again. The accounts they are of."""
    ended = await session.scalars(
        update(_EMAIL)
        .where(_EMAIL.state == "sending", _EMAIL.begun_at <= from_now(-after_seconds))
        .values(state="unconfirmed", ended_at=func.now())
        .returning(_EMAIL.account_id)
    )
    accounts = set(ended)
    for account_id in accounts:
        await publish_event(session, account_id, ApplicationsChanged())
    return accounts


async def _end(session: AsyncSession, claim: EmailClaim, outcome: dict[str, object]) -> None:
    ended = await session.scalar(
        update(_EMAIL)
        .where(
            _EMAIL.account_id == claim.account_id,
            _EMAIL.posting_id == claim.posting_id,
            _EMAIL.state == "sending",
        )
        .values(outcome)
        .returning(_EMAIL.posting_id)
    )
    if ended is not None:
        await publish_event(session, claim.account_id, ApplicationsChanged())


def _may_be_sent(pace: SendingPace) -> ColumnElement[bool]:
    paused = exists().where(
        AgentStateRecord.account_id == _EMAIL.account_id, AgentStateRecord.paused
    )
    allowed = exists().where(
        _MAILBOX.account_id == _EMAIL.account_id,
        or_(~_EMAIL.by_agent, _MAILBOX.sends_automatically),
    )
    return and_(
        _EMAIL.state == "approved",
        has_arrived(),
        allowed,
        ~paused,
        _begun_within(timedelta(days=1)) < pace.per_day,
        _begun_within(timedelta(seconds=pace.gap_seconds)) == 0,
    )


def _begun_within(period: timedelta) -> ColumnElement[int]:
    other = aliased(RecruiterEmailRecord)
    return (
        select(func.count())
        .where(other.account_id == _EMAIL.account_id, other.begun_at > func.now() - period)
        .scalar_subquery()
    )
