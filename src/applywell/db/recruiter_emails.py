"""Emails to recruiters, until one is approved. Locks are taken in the order mailbox, email."""

from uuid import UUID

from sqlalchemy import ColumnElement, and_, exists, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from applywell.db.clock import from_now, lease_until
from applywell.db.events import publish_event
from applywell.db.models import (
    AgentStateRecord,
    ConnectedMailboxRecord,
    JobBoardRecord,
    JobPostingRecord,
    RecruiterEmailRecord,
    SubmissionRecord,
)
from applywell.db.posting_readings import read_requirements
from applywell.db.profile_facts import list_confirmed_facts
from applywell.schemas.applications import WantedJob
from applywell.schemas.events import ApplicationsChanged
from applywell.schemas.recruiter_contact import RecruiterContact
from applywell.schemas.recruiter_emails import (
    LEFT_STATES,
    OPEN_STATES,
    EmailBasis,
    EmailClaim,
    EmailProblem,
    EmailState,
    EmailText,
    ListedEmail,
    RecruiterEmail,
)
from applywell.schemas.submission_states import SubmissionState

_EMAIL = RecruiterEmailRecord
_MAILBOX = ConnectedMailboxRecord
# Only what is known to have reached the employer is worth an email.
_ARRIVED: tuple[SubmissionState, ...] = ("sent", "by_hand")
_NO_CLAIM = {"next_step_at": None, "leased_until": None, "unfinished_claims": 0}
_COMPANY = func.coalesce(JobBoardRecord.company, JobPostingRecord.company)


async def find_recruiter_email(session: AsyncSession, job: WantedJob) -> RecruiterEmail | None:
    record = await session.get(_EMAIL, (job.account_id, job.posting_id), populate_existing=True)
    if record is None:
        return None
    text = {"subject": record.subject, "body": record.body} if record.body else None
    return RecruiterEmail.model_validate(
        {
            "state": record.state,
            "contact": record.contact,
            "text": text,
            "by_agent": record.by_agent,
            "problem": record.problem,
            "ended_at": record.ended_at,
        }
    )


async def list_recruiter_emails(session: AsyncSession, account_id: UUID) -> tuple[ListedEmail, ...]:
    """Without those about an application that the person took back before they were sent."""
    found = await session.execute(
        select(
            _EMAIL.posting_id,
            JobPostingRecord.title,
            _COMPANY.label("company"),
            _EMAIL.state,
            _EMAIL.contact["address"].astext.label("address"),
            _EMAIL.ended_at,
        )
        .join(JobPostingRecord, JobPostingRecord.id == _EMAIL.posting_id)
        .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
        .where(_EMAIL.account_id == account_id, or_(_EMAIL.state.in_(LEFT_STATES), has_arrived()))
        .order_by(func.coalesce(_EMAIL.ended_at, _EMAIL.created_at).desc(), _EMAIL.posting_id)
    )
    return tuple(ListedEmail.model_validate(row) for row in found.mappings())


async def plan_recruiter_emails(session: AsyncSession) -> None:
    """For what reached an employer since the mailbox was connected."""
    paused = exists().where(
        AgentStateRecord.account_id == SubmissionRecord.account_id, AgentStateRecord.paused
    )
    applied = (
        select(
            SubmissionRecord.account_id,
            SubmissionRecord.posting_id,
            literal("preparing"),
            func.now(),
        )
        .join(_MAILBOX, _MAILBOX.account_id == SubmissionRecord.account_id)
        .where(
            SubmissionRecord.state.in_(_ARRIVED),
            SubmissionRecord.ended_at > _MAILBOX.connected_at,
            ~paused,
            ~exists().where(
                _EMAIL.account_id == SubmissionRecord.account_id,
                _EMAIL.posting_id == SubmissionRecord.posting_id,
            ),
        )
    )
    await session.execute(
        insert(_EMAIL)
        .from_select(
            [_EMAIL.account_id, _EMAIL.posting_id, _EMAIL.state, _EMAIL.next_step_at], applied
        )
        .on_conflict_do_nothing()
    )


async def ask_for_recruiter_email(
    session: AsyncSession, job: WantedJob, contact: RecruiterContact | None = None
) -> bool:
    """To this address, or to the one that is known or can be found. False when there is nothing
    to write about, or an email is on its way already."""
    if not await _is_possible(session, job):
        return False
    asked = _NO_CLAIM | {
        "state": "preparing",
        "next_step_at": func.now(),
        "subject": None,
        "body": None,
        "by_agent": False,
        "problem": None,
    }
    chosen = {} if contact is None else {"contact": contact.model_dump(mode="json")}
    recorded = await session.scalar(
        insert(_EMAIL)
        .values(account_id=job.account_id, posting_id=job.posting_id, **asked, **chosen)
        .on_conflict_do_update(
            index_elements=[_EMAIL.account_id, _EMAIL.posting_id],
            set_=asked | chosen,
            where=_EMAIL.state.in_(OPEN_STATES),
        )
        .returning(_EMAIL.posting_id)
    )
    if recorded is None:
        return False
    await publish_event(session, job.account_id, ApplicationsChanged())
    return True


async def emails_to_prepare(session: AsyncSession, limit: int) -> tuple[WantedJob, ...]:
    due = await session.execute(
        select(_EMAIL.account_id, _EMAIL.posting_id)
        .where(_EMAIL.state == "preparing", _EMAIL.next_step_at <= func.now())
        .order_by(_EMAIL.next_step_at, _EMAIL.posting_id)
        .limit(limit)
    )
    return tuple(WantedJob.model_validate(row) for row in due.mappings())


async def claim_email_to_prepare(
    session: AsyncSession, job: WantedJob, lease_seconds: float
) -> EmailClaim | None:
    return await claim_email(session, job, lease_seconds, _EMAIL.state == "preparing")


async def claim_email(
    session: AsyncSession, job: WantedJob, lease_seconds: float, condition: ColumnElement[bool]
) -> EmailClaim | None:
    lease_end = lease_until(lease_seconds)
    claimed = await session.execute(
        update(_EMAIL)
        .where(is_about(job), _EMAIL.next_step_at <= func.clock_timestamp(), condition)
        .values(
            next_step_at=lease_end,
            leased_until=lease_end,
            unfinished_claims=_EMAIL.unfinished_claims + 1,
        )
        .returning(
            _EMAIL.account_id,
            _EMAIL.posting_id,
            _EMAIL.leased_until,
            _EMAIL.unfinished_claims.label("attempt"),
        )
    )
    row = claimed.mappings().one_or_none()
    return None if row is None else EmailClaim.model_validate(row)


async def load_email_basis(session: AsyncSession, claim: EmailClaim) -> EmailBasis:
    found = await session.execute(
        select(
            JobPostingRecord.title,
            JobPostingRecord.description,
            _COMPANY.label("company"),
            _EMAIL.contact,
        )
        .select_from(_EMAIL)
        .join(JobPostingRecord, JobPostingRecord.id == _EMAIL.posting_id)
        .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
        .where(_EMAIL.account_id == claim.account_id, _EMAIL.posting_id == claim.posting_id)
    )
    asked = await read_requirements(session, [claim.posting_id])
    return EmailBasis.model_validate(
        {
            **found.mappings().one(),
            "asked": asked.get(claim.posting_id),
            "facts": await list_confirmed_facts(session, claim.account_id),
        }
    )


async def keep_contact(session: AsyncSession, claim: EmailClaim, contact: RecruiterContact) -> None:
    """Before the text is written, so that another attempt does not look for it again."""
    await session.execute(
        update(_EMAIL).where(is_held(claim)).values(contact=contact.model_dump(mode="json"))
    )


async def keep_email_text(session: AsyncSession, claim: EmailClaim, text: EmailText) -> bool:
    """It waits for the person then. False when this claim no longer holds."""
    return await end_email_claim(session, claim, "to_check", subject=text.subject, body=text.body)


async def end_without_email(
    session: AsyncSession, claim: EmailClaim, problem: EmailProblem | None = None
) -> bool:
    """Without a problem, nobody was found to write to."""
    state: EmailState = "not_written" if problem else "no_contact"
    return await end_email_claim(session, claim, state, problem=problem)


async def end_email_claim(
    session: AsyncSession, claim: EmailClaim, state: EmailState, **outcome: object
) -> bool:
    ended = await session.scalar(
        update(_EMAIL)
        .where(is_held(claim))
        .values(state=state, approved_key=None, **_NO_CLAIM, **outcome)
        .returning(_EMAIL.posting_id)
    )
    if ended is None:
        return False
    await publish_event(session, claim.account_id, ApplicationsChanged())
    return True


async def put_back_email(
    session: AsyncSession, claim: EmailClaim, delay_seconds: float, *, counts: bool
) -> None:
    """Not counted when nothing went wrong with this email."""
    finished = 0 if counts else 1
    await session.execute(
        update(_EMAIL)
        .where(is_held(claim))
        .values(
            next_step_at=from_now(delay_seconds),
            leased_until=None,
            unfinished_claims=_EMAIL.unfinished_claims - finished,
        )
    )


async def may_send_by_itself(session: AsyncSession, job: WantedJob) -> bool:
    """Held until the end of the transaction, so that turning it off sees what it approved. Never
    a second time to one address: who does not want to hear more is only known to the person."""
    allowed = await session.scalar(
        select(_MAILBOX.account_id)
        .where(_MAILBOX.account_id == job.account_id, _MAILBOX.sends_automatically)
        .with_for_update()
    )
    return allowed is not None and not await was_written_to(session, job)


async def was_written_to(session: AsyncSession, job: WantedJob) -> bool:
    """Whether the address of this email got one about another job, or is about to."""
    other = aliased(RecruiterEmailRecord)
    address, other_address = (
        func.lower(record.contact["address"].astext) for record in (_EMAIL, other)
    )
    found = await session.scalar(
        select(other.posting_id)
        .select_from(_EMAIL)
        .join(other, and_(other.account_id == _EMAIL.account_id, other_address == address))
        .where(
            is_about(job),
            other.posting_id != _EMAIL.posting_id,
            other.state.in_(("approved", *LEFT_STATES)),
        )
        .limit(1)
    )
    return found is not None


async def approve_recruiter_email(
    session: AsyncSession, job: WantedJob, text: EmailText, key: str, *, by_agent: bool = False
) -> bool:
    """The key is that of the whole email with this text."""
    approved = await session.scalar(
        update(_EMAIL)
        .where(is_about(job), _EMAIL.state.in_(("to_check", "not_sent")))
        .values(
            _NO_CLAIM
            | {
                "state": "approved",
                "next_step_at": func.now(),
                "subject": text.subject,
                "body": text.body,
                "by_agent": by_agent,
                "approved_key": key,
                "problem": None,
            }
        )
        .returning(_EMAIL.posting_id)
    )
    if approved is None:
        return False
    await publish_event(session, job.account_id, ApplicationsChanged())
    return True


async def take_back_recruiter_email(session: AsyncSession, job: WantedJob) -> bool:
    """Only until its sending has begun."""
    return await _change(session, job, ("approved",), "to_check")


async def decline_recruiter_email(session: AsyncSession, job: WantedJob) -> bool:
    return await _change(
        session, job, tuple(one for one in OPEN_STATES if one != "not_wanted"), "not_wanted"
    )


async def settle_unconfirmed_email(session: AsyncSession, job: WantedJob, *, left: bool) -> bool:
    """Only the person can look whether it is among the sent ones of their mailbox."""
    return await _change(session, job, ("unconfirmed",), "sent" if left else "to_check")


async def withdraw_approved_emails(
    session: AsyncSession, account_id: UUID, *, of_the_agent_only: bool = False
) -> None:
    """They wait for the person again. A sending that has begun goes on."""
    withdrawn = await session.scalars(
        update(_EMAIL)
        .where(
            _EMAIL.account_id == account_id,
            _EMAIL.state == "approved",
            _EMAIL.by_agent if of_the_agent_only else literal(True),
        )
        .values(_NO_CLAIM | {"state": "to_check", "approved_key": None, "by_agent": False})
        .returning(_EMAIL.posting_id)
    )
    if withdrawn.all():
        await publish_event(session, account_id, ApplicationsChanged())


def is_about(job: WantedJob) -> ColumnElement[bool]:
    return and_(_EMAIL.account_id == job.account_id, _EMAIL.posting_id == job.posting_id)


def is_held(claim: EmailClaim) -> ColumnElement[bool]:
    return and_(
        _EMAIL.account_id == claim.account_id,
        _EMAIL.posting_id == claim.posting_id,
        _EMAIL.leased_until == claim.leased_until,
    )


def has_arrived() -> ColumnElement[bool]:
    """Whether the application that the email speaks of is with the employer."""
    return exists().where(
        SubmissionRecord.account_id == _EMAIL.account_id,
        SubmissionRecord.posting_id == _EMAIL.posting_id,
        SubmissionRecord.state.in_(_ARRIVED),
    )


async def _is_possible(session: AsyncSession, job: WantedJob) -> bool:
    found = await session.scalar(
        select(SubmissionRecord.id)
        .join(_MAILBOX, _MAILBOX.account_id == SubmissionRecord.account_id)
        .where(
            SubmissionRecord.account_id == job.account_id,
            SubmissionRecord.posting_id == job.posting_id,
            SubmissionRecord.state.in_(_ARRIVED),
        )
    )
    return found is not None


async def _change(
    session: AsyncSession, job: WantedJob, before: tuple[EmailState, ...], after: EmailState
) -> bool:
    changed = await session.scalar(
        update(_EMAIL)
        .where(is_about(job), _EMAIL.state.in_(before))
        .values(
            _NO_CLAIM | {"state": after, "approved_key": None, "by_agent": False, "problem": None}
        )
        .returning(_EMAIL.posting_id)
    )
    if changed is None:
        return False
    await publish_event(session, job.account_id, ApplicationsChanged())
    return True
