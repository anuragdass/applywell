"""What autopilot may do for an account, and how much room its limits leave.

Locks are taken in the order account, decisions, application, autopilot, submission.
"""

from collections import Counter
from collections.abc import Sequence
from datetime import timedelta
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Text,
    and_,
    cast,
    delete,
    distinct,
    exists,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.accounts import require_account
from applywell.db.events import publish_event
from applywell.db.job_decisions import decision_counts, wants_to_apply
from applywell.db.models import (
    AgentStateRecord,
    ApplicationRecord,
    AutopilotRecord,
    JobBoardRecord,
    JobDecisionRecord,
    JobPostingRecord,
    SubmissionRecord,
)
from applywell.db.submission_guard import begun_for
from applywell.db.submissions import approve
from applywell.schemas.application_forms import PLATFORMS_TO_APPLY_ON
from applywell.schemas.applications import WantedJob
from applywell.schemas.autopilot import Autopilot, AutopilotRules, CompanyLimit, JobOffer
from applywell.schemas.events import ApplicationsChanged
from applywell.schemas.jobs import Platform
from applywell.schemas.submission_states import BEGUN_STATES

_AUTOPILOT = AutopilotRecord
_COMPANY = func.coalesce(
    func.nullif(JobBoardRecord.company_key, ""),
    func.nullif(JobPostingRecord.company_key, ""),
    cast(JobBoardRecord.id, Text),
)


async def read_autopilot(session: AsyncSession, account_id: UUID) -> Autopilot | None:
    found = await session.execute(
        select(_AUTOPILOT.turned_on, _AUTOPILOT.per_day, _AUTOPILOT.may_miss).where(
            _AUTOPILOT.account_id == account_id
        )
    )
    row = found.mappings().one_or_none()
    return None if row is None else Autopilot.model_validate(row)


async def count_sent_with_approval(session: AsyncSession, account_id: UUID) -> int:
    """Only those that the person approved themselves."""
    counted = await session.execute(
        select(func.count())
        .select_from(SubmissionRecord)
        .where(
            SubmissionRecord.account_id == account_id,
            SubmissionRecord.state == "sent",
            ~SubmissionRecord.by_agent,
        )
    )
    return counted.scalar_one()


async def turn_on(session: AsyncSession, account_id: UUID, rules: AutopilotRules) -> None:
    """What already waits for the person goes on waiting for them."""
    await require_account(session, account_id, one_at_a_time=True)
    before = await read_autopilot(session, account_id)
    if before is None or not before.turned_on:
        await _hold_what_waits(session, account_id)
    chosen = rules.model_dump() | {"turned_on": True, "updated_at": func.now()}
    await session.execute(
        insert(_AUTOPILOT)
        .values(account_id=account_id, **chosen)
        .on_conflict_do_update(index_elements=[_AUTOPILOT.account_id], set_=chosen)
    )


async def turn_off(session: AsyncSession, account_id: UUID) -> None:
    """What it approved waits for the person again. A sending that has begun goes on."""
    await require_account(session, account_id, one_at_a_time=True)
    await session.execute(
        update(_AUTOPILOT)
        .where(_AUTOPILOT.account_id == account_id, _AUTOPILOT.turned_on)
        .values(turned_on=False, updated_at=func.now())
    )
    withdrawn = await session.scalars(
        delete(SubmissionRecord)
        .where(
            SubmissionRecord.account_id == account_id,
            SubmissionRecord.by_agent,
            SubmissionRecord.state == "approved",
        )
        .returning(SubmissionRecord.id)
    )
    if withdrawn.all():
        await publish_event(session, account_id, ApplicationsChanged())


async def approve_for_the_person(
    session: AsyncSession, job: WantedJob, limit: CompanyLimit
) -> bool:
    """For an application that has just become ready. False when the person has to approve it."""
    held_back = await session.scalar(
        select(ApplicationRecord.held_back)
        .where(
            ApplicationRecord.account_id == job.account_id,
            ApplicationRecord.posting_id == job.posting_id,
        )
        .with_for_update()
    )
    if held_back is not False:
        return False
    # Held, so that turning it off sees this approval, and so that approvals count each other.
    allowed = await session.scalar(
        select(_AUTOPILOT.account_id)
        .where(_AUTOPILOT.account_id == job.account_id, _AUTOPILOT.turned_on)
        .with_for_update()
    )
    if allowed is None:
        return False
    company = (await _companies_of(session, [job.posting_id]))[job.posting_id]
    taken = await _count_by_company(session, job.account_id, _applied(limit))
    if taken[company] >= limit.applications:
        return False
    return await approve(session, job, by_agent=True)


async def accounts_on_autopilot(session: AsyncSession, limit: int) -> Sequence[UUID]:
    """Drawn by lot, so that each gets its turn however many there are."""
    drawn = await session.scalars(
        select(_AUTOPILOT.account_id).where(_is_running()).order_by(func.random()).limit(limit)
    )
    return drawn.all()


async def room_for_jobs(session: AsyncSession, account_id: UUID) -> int:
    """How many more jobs it may choose now: a day's worth, less what it has not finished."""
    per_day = await session.scalar(
        select(_AUTOPILOT.per_day).where(_AUTOPILOT.account_id == account_id, _is_running())
    )
    if per_day is None:
        return 0
    under_way = and_(
        decision_counts(),
        ~begun_for(JobDecisionRecord.account_id, JobDecisionRecord.posting_id),
        ApplicationRecord.state.is_distinct_from("cannot_continue"),
    )
    chosen = await session.execute(
        select(
            func.count().filter(JobDecisionRecord.decided_at > func.now() - timedelta(days=1)),
            func.count().filter(under_way),
        )
        .select_from(JobDecisionRecord)
        .join(JobPostingRecord, JobPostingRecord.id == JobDecisionRecord.posting_id)
        .outerjoin(
            ApplicationRecord,
            and_(
                ApplicationRecord.account_id == JobDecisionRecord.account_id,
                ApplicationRecord.posting_id == JobDecisionRecord.posting_id,
            ),
        )
        .where(
            JobDecisionRecord.account_id == account_id,
            JobDecisionRecord.by_agent,
            JobDecisionRecord.decision == "apply",
        )
    )
    today, unfinished = chosen.one()
    return max(per_day - max(today, unfinished), 0)


async def read_offers(
    session: AsyncSession, account_id: UUID, posting_ids: Sequence[UUID], limit: CompanyLimit
) -> dict[UUID, JobOffer]:
    """Those whose form can be read, each with how many more its company may get."""
    companies = await _companies_of(session, posting_ids, platforms=PLATFORMS_TO_APPLY_ON)
    chosen = and_(wants_to_apply(), SubmissionRecord.id.is_(None))
    taken = await _count_by_company(session, account_id, or_(_applied(limit), chosen))
    return {
        posting_id: JobOffer(company=company, room=max(limit.applications - taken[company], 0))
        for posting_id, company in companies.items()
    }


async def _hold_what_waits(session: AsyncSession, account_id: UUID) -> None:
    waiting = (
        select(ApplicationRecord.id)
        .where(
            ApplicationRecord.account_id == account_id,
            ApplicationRecord.state == "ready",
            ~exists().where(
                SubmissionRecord.account_id == ApplicationRecord.account_id,
                SubmissionRecord.posting_id == ApplicationRecord.posting_id,
                SubmissionRecord.state != "stopped",
            ),
        )
        .order_by(ApplicationRecord.id)
        .with_for_update()
    )
    ids = (await session.scalars(waiting)).all()
    await session.execute(
        update(ApplicationRecord).where(ApplicationRecord.id.in_(ids)).values(held_back=True)
    )


def _is_running() -> ColumnElement[bool]:
    paused = exists().where(
        AgentStateRecord.account_id == _AUTOPILOT.account_id, AgentStateRecord.paused
    )
    return and_(_AUTOPILOT.turned_on, ~paused)


async def _companies_of(
    session: AsyncSession,
    posting_ids: Sequence[UUID],
    *,
    platforms: Sequence[Platform] | None = None,
) -> dict[UUID, str]:
    query = (
        select(JobPostingRecord.id, _COMPANY)
        .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
        .where(JobPostingRecord.id.in_(posting_ids))
    )
    if platforms is not None:
        query = query.where(JobBoardRecord.platform.in_(platforms))
    return dict((await session.execute(query)).all())


def _applied(limit: CompanyLimit) -> ColumnElement[bool]:
    """Sent within the period, by whomever, or approved and still to be sent."""
    # Of the two times the later one counts, and either can be missing.
    applied_at = func.greatest(SubmissionRecord.begun_at, SubmissionRecord.ended_at)
    return or_(
        SubmissionRecord.state == "approved",
        and_(
            SubmissionRecord.state.in_(BEGUN_STATES),
            applied_at > func.now() - timedelta(days=limit.days),
        ),
    )


async def _count_by_company(
    session: AsyncSession, account_id: UUID, counted: ColumnElement[bool]
) -> Counter[str]:
    found = await session.execute(
        select(_COMPANY, func.count(distinct(JobPostingRecord.same_job_id)))
        .select_from(JobPostingRecord)
        .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
        .outerjoin(
            SubmissionRecord,
            and_(
                SubmissionRecord.posting_id == JobPostingRecord.id,
                SubmissionRecord.account_id == account_id,
            ),
        )
        .outerjoin(
            JobDecisionRecord,
            and_(
                JobDecisionRecord.posting_id == JobPostingRecord.id,
                JobDecisionRecord.account_id == account_id,
            ),
        )
        .where(
            or_(SubmissionRecord.id.is_not(None), JobDecisionRecord.decision.is_not(None)), counted
        )
        .group_by(_COMPANY)
    )
    return Counter(dict(found.all()))
