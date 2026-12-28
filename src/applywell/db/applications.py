from collections.abc import Sequence
from datetime import timedelta
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    DateTime,
    Text,
    and_,
    cast,
    delete,
    func,
    literal,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import aggregate_order_by, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from applywell.db.clock import from_now
from applywell.db.events import publish_event
from applywell.db.job_decisions import wants_to_apply
from applywell.db.models import (
    AccountRecord,
    ApplicationAnswerRecord,
    ApplicationFormRecord,
    ApplicationRecord,
    JobBoardRecord,
    JobDecisionRecord,
    JobPostingRecord,
    ProfileFactRecord,
    ResumeRecord,
)
from applywell.db.profile_facts import list_confirmed_facts
from applywell.schemas.applications import (
    ApplicationBasis,
    ApplicationClaim,
    ApplicationState,
    SettledQuestion,
    WantedJob,
)
from applywell.schemas.events import ApplicationsChanged

_APPLICATION = ApplicationRecord
_ANSWER = ApplicationAnswerRecord


async def applications_to_prepare(session: AsyncSession, limit: int) -> tuple[WantedJob, ...]:
    """Jobs people want to apply to whose form is read and whose answers are not up to date."""
    due = await session.execute(
        select(JobDecisionRecord.account_id, JobDecisionRecord.posting_id)
        .join(JobPostingRecord, JobPostingRecord.id == JobDecisionRecord.posting_id)
        .join(ApplicationFormRecord, ApplicationFormRecord.posting_id == JobPostingRecord.id)
        .outerjoin(
            _APPLICATION,
            and_(
                _APPLICATION.account_id == JobDecisionRecord.account_id,
                _APPLICATION.posting_id == JobDecisionRecord.posting_id,
            ),
        )
        .where(
            wants_to_apply(),
            ApplicationFormRecord.read_at.is_not(None),
            or_(_APPLICATION.id.is_(None), _is_due(_basis_key(JobDecisionRecord.account_id))),
        )
        .order_by(JobDecisionRecord.decided_at, JobDecisionRecord.posting_id)
        .limit(limit)
    )
    return tuple(WantedJob(account_id=row.account_id, posting_id=row.posting_id) for row in due)


async def claim_application(
    session: AsyncSession, job: WantedJob, lease_seconds: float
) -> ApplicationClaim | None:
    wanted = await session.scalar(
        select(_basis_key(JobDecisionRecord.account_id))
        .select_from(JobDecisionRecord)
        .join(JobPostingRecord, JobPostingRecord.id == JobDecisionRecord.posting_id)
        .where(
            JobDecisionRecord.account_id == job.account_id,
            JobDecisionRecord.posting_id == job.posting_id,
            wants_to_apply(),
        )
        .with_for_update(read=True, key_share=True, of=JobDecisionRecord)
    )
    if wanted is None:
        return None
    # now() and not clock_timestamp(): both columns have to get the very same time.
    lease_end = func.now(type_=DateTime(timezone=True)) + timedelta(seconds=lease_seconds)
    claimed = {"state": "preparing", "next_step_at": lease_end, "leased_until": lease_end}
    result = await session.execute(
        insert(_APPLICATION)
        .values(
            account_id=job.account_id, posting_id=job.posting_id, unfinished_claims=1, **claimed
        )
        .on_conflict_do_update(
            index_elements=[_APPLICATION.account_id, _APPLICATION.posting_id],
            set_=claimed | {"unfinished_claims": _APPLICATION.unfinished_claims + 1},
            where=_is_due(wanted),
        )
        .returning(_APPLICATION.id, _APPLICATION.leased_until, _APPLICATION.unfinished_claims)
    )
    row = result.one_or_none()
    if row is None:
        return None
    application_id, leased_until, attempt = row
    return ApplicationClaim(
        application_id=application_id,
        account_id=job.account_id,
        posting_id=job.posting_id,
        leased_until=leased_until,
        attempt=attempt,
    )


async def load_basis(session: AsyncSession, claim: ApplicationClaim) -> ApplicationBasis | None:
    """None when the application was withdrawn meanwhile."""
    found = await session.execute(
        select(
            _basis_key(AccountRecord.id).label("basis_key"),
            ApplicationFormRecord.form,
            func.coalesce(JobBoardRecord.company, JobPostingRecord.company).label("company"),
            JobPostingRecord.locations,
            AccountRecord.email,
            ResumeRecord.format.label("resume_format"),
        )
        .select_from(_APPLICATION)
        .join(AccountRecord, AccountRecord.id == _APPLICATION.account_id)
        .join(JobPostingRecord, JobPostingRecord.id == _APPLICATION.posting_id)
        .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
        .join(ApplicationFormRecord, ApplicationFormRecord.posting_id == JobPostingRecord.id)
        .outerjoin(ResumeRecord, ResumeRecord.account_id == AccountRecord.id)
        .where(_APPLICATION.id == claim.application_id)
    )
    row = found.mappings().one_or_none()
    if row is None:
        return None
    settled = await session.execute(
        select(_ANSWER.outcome, _ANSWER.facts_key).where(
            _ANSWER.application_id == claim.application_id
        )
    )
    return ApplicationBasis.model_validate(
        {
            **row,
            "facts": await list_confirmed_facts(session, claim.account_id),
            "settled": tuple(settled.mappings()),
        }
    )


async def finish_preparation(
    session: AsyncSession,
    claim: ApplicationClaim,
    basis_key: str,
    settled: Sequence[SettledQuestion],
    state: ApplicationState,
) -> None:
    kept = await _end_claim(
        session, claim, state=state, next_step_at=None, unfinished_claims=0, basis_key=basis_key
    )
    if not kept:
        return
    await _keep_answers(session, claim.application_id, settled)
    await publish_event(session, claim.account_id, ApplicationsChanged())


async def put_back_failed_preparation(
    session: AsyncSession, claim: ApplicationClaim, delay_seconds: float
) -> None:
    await _end_claim(session, claim, next_step_at=from_now(delay_seconds))


async def put_back_waiting_preparation(
    session: AsyncSession, claim: ApplicationClaim, delay_seconds: float
) -> None:
    """The AI could not serve, which costs the application no attempt."""
    await _end_claim(
        session,
        claim,
        next_step_at=from_now(delay_seconds),
        unfinished_claims=_APPLICATION.unfinished_claims - 1,
    )


async def _end_claim(session: AsyncSession, claim: ApplicationClaim, **outcome: object) -> bool:
    """Writes nothing when a newer claim, known by its other lease end, has taken over."""
    ended = await session.scalar(
        update(_APPLICATION)
        .where(
            _APPLICATION.id == claim.application_id,
            _APPLICATION.leased_until == claim.leased_until,
        )
        .values(leased_until=None, updated_at=func.now(), **outcome)
        .returning(_APPLICATION.id)
    )
    return ended is not None


async def _keep_answers(
    session: AsyncSession, application_id: UUID, settled: Sequence[SettledQuestion]
) -> None:
    await session.execute(
        delete(_ANSWER).where(
            _ANSWER.application_id == application_id,
            _ANSWER.question_id.not_in([one.outcome.question_id for one in settled]),
        )
    )
    if not settled:
        return
    statement = insert(_ANSWER).values(
        [
            {
                "application_id": application_id,
                "question_id": one.outcome.question_id,
                "outcome": one.outcome.model_dump(mode="json"),
                "facts_key": one.facts_key,
            }
            for one in settled
        ]
    )
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[_ANSWER.application_id, _ANSWER.question_id],
            set_={
                "outcome": statement.excluded.outcome,
                "facts_key": statement.excluded.facts_key,
            },
        )
    )


def _is_due(basis_key: ColumnElement[str] | str) -> ColumnElement[bool]:
    return or_(
        _APPLICATION.next_step_at <= func.clock_timestamp(),
        and_(
            _APPLICATION.next_step_at.is_(None), _APPLICATION.basis_key.is_distinct_from(basis_key)
        ),
    )


def _basis_key(account_id: InstrumentedAttribute[UUID]) -> ColumnElement[str]:
    """Changes with every confirmed fact and with the resume."""
    fact = func.concat(cast(ProfileFactRecord.id, Text), cast(ProfileFactRecord.value, Text))
    facts = (
        select(func.string_agg(fact, aggregate_order_by(literal("\n"), ProfileFactRecord.id)))
        .where(
            ProfileFactRecord.account_id == account_id, ProfileFactRecord.confirmed_at.is_not(None)
        )
        .correlate_except(ProfileFactRecord)
        .scalar_subquery()
    )
    resume = (
        select(func.concat(cast(ResumeRecord.id, Text), cast(ResumeRecord.uploaded_at, Text)))
        .where(ResumeRecord.account_id == account_id)
        .correlate_except(ResumeRecord)
        .scalar_subquery()
    )
    return func.md5(func.concat(facts, "\n", resume), type_=Text)
