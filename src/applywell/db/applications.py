from collections.abc import Collection, Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Date,
    Text,
    and_,
    case,
    cast,
    delete,
    exists,
    false,
    func,
    literal,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import aggregate_order_by, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, aliased

from applywell.db.accounts import lock_account
from applywell.db.clock import from_now, lease_until
from applywell.db.events import publish_event
from applywell.db.fitted_resumes import find_fitted_resume
from applywell.db.given_answers import list_given_answers
from applywell.db.job_decisions import decision_counts, hold_decision, wants_to_apply
from applywell.db.models import (
    AccountRecord,
    ApplicationAnswerRecord,
    ApplicationFormRecord,
    ApplicationRecord,
    GivenAnswerRecord,
    JobBoardRecord,
    JobDecisionRecord,
    JobPostingRecord,
    ProfileFactRecord,
    ResumeRecord,
    SubmissionRecord,
)
from applywell.db.posting_readings import read_requirements
from applywell.db.profile_facts import list_confirmed_facts
from applywell.db.submission_guard import begun_for, lock_applications, withdraw_unsent
from applywell.schemas.application_answers import ForThePerson
from applywell.schemas.applications import (
    ApplicationBasis,
    ApplicationClaim,
    ApplicationState,
    SettledQuestion,
    StoredApplication,
    WantedApplication,
    WantedJob,
)
from applywell.schemas.events import ApplicationsChanged
from applywell.schemas.jobs import APPLIED_BY_HAND

_APPLICATION = ApplicationRecord
_ANSWER = ApplicationAnswerRecord
# One higher whenever the rules change, so that whatever has not been sent is answered anew.
ANSWERING_RULES = "13"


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
            ~begun_for(JobDecisionRecord.account_id, JobDecisionRecord.posting_id),
            ApplicationFormRecord.read_at.is_not(None),
            or_(_APPLICATION.id.is_(None), is_due(basis_key(JobDecisionRecord.account_id))),
        )
        .order_by(JobDecisionRecord.decided_at, JobDecisionRecord.posting_id)
        .limit(limit)
    )
    return tuple(WantedJob(account_id=row.account_id, posting_id=row.posting_id) for row in due)


async def claim_application(
    session: AsyncSession, job: WantedJob, lease_seconds: float
) -> ApplicationClaim | None:
    await lock_account(session, job.account_id)
    await hold_decision(session, job.account_id, job.posting_id)
    wanted = await session.scalar(
        select(basis_key(JobDecisionRecord.account_id))
        .select_from(JobDecisionRecord)
        .join(JobPostingRecord, JobPostingRecord.id == JobDecisionRecord.posting_id)
        .where(
            JobDecisionRecord.account_id == job.account_id,
            JobDecisionRecord.posting_id == job.posting_id,
            wants_to_apply(),
            ~begun_for(JobDecisionRecord.account_id, JobDecisionRecord.posting_id),
        )
        .with_for_update(read=True, key_share=True, of=JobDecisionRecord)
    )
    if wanted is None:
        return None
    # An upsert cannot ask for the submission of the row that it changes.
    await session.execute(
        update(_APPLICATION)
        .where(
            _APPLICATION.account_id == job.account_id,
            _APPLICATION.posting_id == job.posting_id,
            is_due(wanted),
        )
        .values(held_back=_waits_for_the_person())
    )
    lease_end = lease_until(lease_seconds)
    claimed = {"state": "preparing", "next_step_at": lease_end, "leased_until": lease_end}
    result = await session.execute(
        insert(_APPLICATION)
        .values(
            account_id=job.account_id, posting_id=job.posting_id, unfinished_claims=1, **claimed
        )
        .on_conflict_do_update(
            index_elements=[_APPLICATION.account_id, _APPLICATION.posting_id],
            set_=claimed | {"unfinished_claims": _APPLICATION.unfinished_claims + 1},
            where=is_due(wanted),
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
            basis_key(AccountRecord.id).label("basis_key"),
            ApplicationFormRecord.form,
            func.coalesce(JobBoardRecord.company, JobPostingRecord.company).label("company"),
            JobPostingRecord.locations,
            JobPostingRecord.title,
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
    settled = await read_answers(session, claim.application_id)
    asked = await read_requirements(session, [claim.posting_id])
    return ApplicationBasis.model_validate(
        {
            **row,
            "facts": await list_confirmed_facts(session, claim.account_id),
            "settled": settled,
            "given": await list_given_answers(session, claim.account_id),
            "asked": asked.get(claim.posting_id),
            "fitted": await find_fitted_resume(session, claim.application_id),
        }
    )


async def finish_preparation(
    session: AsyncSession,
    claim: ApplicationClaim,
    basis_key: str,
    settled: Sequence[SettledQuestion],
    state: ApplicationState,
) -> bool | None:
    """Whether the person is now asked for something that they do not know of yet. What was approved
    before has to be approved again. None, and nothing written, when a newer claim has taken over
    or the application was changed meanwhile."""
    held = await lock_applications(
        session,
        _APPLICATION.id == claim.application_id,
        _APPLICATION.leased_until == claim.leased_until,
    )
    if not held:
        return None
    await _end_claim(
        session,
        claim,
        state=state,
        next_step_at=None,
        unfinished_claims=0,
        basis_key=basis_key,
        held_back=_waits_for_the_person(),
        approval_ended=or_(_APPLICATION.approval_ended, _is_approved_by_the_person()),
    )
    withdrawn = await withdraw_unsent(session, claim.account_id, [claim.posting_id])
    before = await read_answers(session, claim.application_id)
    await _keep_answers(session, claim.application_id, settled)
    await publish_event(session, claim.account_id, ApplicationsChanged())
    if state == "ready":
        return withdrawn or not before or bool(_open_questions(before))
    return state == "needs_you" and not _open_questions(settled) <= _open_questions(before)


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


async def list_wanted(
    session: AsyncSession, account_id: UUID, *, only: UUID | None = None
) -> tuple[WantedApplication, ...]:
    """Every job the person said yes to, the latest first."""
    open_questions = (
        select(func.count())
        .where(
            _ANSWER.application_id == _APPLICATION.id,
            _ANSWER.outcome["outcome"].astext == "for_the_person",
        )
        .correlate(_APPLICATION)
        .scalar_subquery()
    )
    basis_now = (
        select(basis_key(AccountRecord.id)).where(AccountRecord.id == account_id).scalar_subquery()
    )
    wanted = (
        select(
            JobPostingRecord.id.label("posting_id"),
            JobPostingRecord.title,
            func.coalesce(JobBoardRecord.company, JobPostingRecord.company).label("company"),
            JobPostingRecord.locations.label("places"),
            JobPostingRecord.url,
            decision_counts().label("still_open"),
            JobBoardRecord.platform.in_(APPLIED_BY_HAND).label("by_hand_only"),
            _APPLICATION.state,
            open_questions.label("open_questions"),
            func.coalesce(and_(_APPLICATION.state == "ready", is_due(basis_now)), false()).label(
                "is_outdated"
            ),
            func.coalesce(_APPLICATION.approval_ended, false()).label("approval_ended"),
            func.coalesce(_waits_for_the_person(), false()).label("held_back"),
            SubmissionRecord.state.label("submission"),
            SubmissionRecord.stop,
            SubmissionRecord.ended_at,
            _news_at().label("news_at"),
            func.coalesce(SubmissionRecord.attended, false()).label("attended"),
            JobDecisionRecord.by_agent.label("chosen_by_agent"),
            func.coalesce(SubmissionRecord.by_agent, false()).label("approved_by_agent"),
        )
        .select_from(JobDecisionRecord)
        .join(JobPostingRecord, JobPostingRecord.id == JobDecisionRecord.posting_id)
        .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
        .outerjoin(
            _APPLICATION,
            and_(
                _APPLICATION.account_id == JobDecisionRecord.account_id,
                _APPLICATION.posting_id == JobDecisionRecord.posting_id,
            ),
        )
        .outerjoin(
            SubmissionRecord,
            and_(
                SubmissionRecord.account_id == JobDecisionRecord.account_id,
                SubmissionRecord.posting_id == JobDecisionRecord.posting_id,
            ),
        )
        .where(JobDecisionRecord.account_id == account_id, JobDecisionRecord.decision == "apply")
        .order_by(JobDecisionRecord.decided_at.desc(), JobPostingRecord.id)
    )
    if only is not None:
        wanted = wanted.where(JobPostingRecord.id == only)
    return tuple(
        WantedApplication.model_validate(row) for row in (await session.execute(wanted)).mappings()
    )


async def record_news(
    session: AsyncSession, account_id: UUID, posting_ids: Collection[UUID]
) -> None:
    """After an alert was planned for them: one that is being sent has been claimed before that, and
    what came up before the claim counts as told."""
    these = _APPLICATION.account_id == account_id, _APPLICATION.posting_id.in_(posting_ids)
    await lock_applications(session, *these)
    await session.execute(update(_APPLICATION).where(*these).values(news_at=from_now(0)))


def _news_at() -> ColumnElement[datetime | None]:
    # Nobody comes back to record it for a sending that ended together with its process.
    interrupted = case((SubmissionRecord.state == "unconfirmed", SubmissionRecord.ended_at))
    return func.greatest(_APPLICATION.news_at, interrupted)


async def find_application(
    session: AsyncSession, job: WantedJob, *, to_change: bool = False
) -> StoredApplication | None:
    query = (
        select(
            _APPLICATION.id.label("application_id"),
            _APPLICATION.state,
            ApplicationFormRecord.form,
            func.coalesce(JobBoardRecord.company, JobPostingRecord.company).label("company"),
            JobPostingRecord.locations,
            AccountRecord.email,
        )
        .join(AccountRecord, AccountRecord.id == _APPLICATION.account_id)
        .join(JobPostingRecord, JobPostingRecord.id == _APPLICATION.posting_id)
        .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
        .join(ApplicationFormRecord, ApplicationFormRecord.posting_id == JobPostingRecord.id)
        .where(_APPLICATION.account_id == job.account_id, _APPLICATION.posting_id == job.posting_id)
    )
    if to_change:
        query = query.with_for_update(of=_APPLICATION)
    row = (await session.execute(query)).mappings().one_or_none()
    if row is None:
        return None
    settled = await read_answers(session, row["application_id"])
    fitted = await find_fitted_resume(session, row["application_id"])
    return StoredApplication.model_validate({**row, "settled": settled, "fitted": fitted})


async def change_answers(
    session: AsyncSession,
    job: WantedJob,
    application_id: UUID,
    changed: Sequence[SettledQuestion],
    state: ApplicationState,
) -> None:
    """A preparation that is under way is started again, since it has not seen these answers. What
    was approved before has to be approved again."""
    await session.execute(
        update(_APPLICATION)
        .where(_APPLICATION.id == application_id)
        .values(
            state=state,
            next_step_at=func.now() if state == "preparing" else None,
            leased_until=None,
            unfinished_claims=0,
            # Whoever changes a finished one is looking through it, also while it is prepared again.
            held_back=or_(_waits_for_the_person(), _is_submitted()),
            approval_ended=or_(_APPLICATION.approval_ended, _is_approved_by_the_person()),
            updated_at=func.now(),
        )
    )
    await withdraw_unsent(session, job.account_id, [job.posting_id])
    await _write_answers(session, application_id, changed)
    await publish_event(session, job.account_id, ApplicationsChanged())


async def prepare_again_if_outdated(session: AsyncSession, job: WantedJob) -> bool:
    """For one that became ready while something that it rests on was changing."""
    again = await session.scalar(
        update(_APPLICATION)
        .where(
            _APPLICATION.account_id == job.account_id,
            _APPLICATION.posting_id == job.posting_id,
            _APPLICATION.state == "ready",
            is_due(basis_key(_APPLICATION.account_id)),
        )
        .values(state="preparing", next_step_at=func.now(), unfinished_claims=0)
        .returning(_APPLICATION.id)
    )
    return again is not None


async def prepare_anew(
    session: AsyncSession, posting_id: UUID, changed_questions: Collection[str]
) -> None:
    """For everybody who has not applied yet, since the form asks something else now. An answer to
    a question that has changed goes, even when the person gave it: it answered other words."""
    locked = await lock_applications(session, _APPLICATION.posting_id == posting_id)
    again = await session.execute(
        update(_APPLICATION)
        .where(
            _APPLICATION.id.in_(locked),
            ~begun_for(_APPLICATION.account_id, _APPLICATION.posting_id),
        )
        .values(
            state="preparing",
            next_step_at=func.now(),
            leased_until=None,
            unfinished_claims=0,
            held_back=_waits_for_the_person(),
        )
        .returning(_APPLICATION.id, _APPLICATION.account_id)
    )
    applications = again.all()
    await session.execute(
        delete(_ANSWER).where(
            _ANSWER.application_id.in_([one.id for one in applications]),
            _ANSWER.question_id.in_(changed_questions),
        )
    )
    for application in applications:
        await publish_event(session, application.account_id, ApplicationsChanged())


def _waits_for_the_person() -> ColumnElement[bool]:
    """Autopilot leaves it alone from its next preparation on: it was left to them or they had
    approved it, it could not be sent, or they are finishing it themselves."""
    return or_(
        _APPLICATION.held_back,
        # Earlier versions stored what they left to the person without the mark.
        and_(_APPLICATION.state == "ready", ~_is_submitted()),
        _is_submitted(or_(SubmissionRecord.state == "stopped", SubmissionRecord.attended)),
        _is_approved_by_the_person(),
    )


def _is_approved_by_the_person() -> ColumnElement[bool]:
    return _is_submitted(SubmissionRecord.state == "approved", ~SubmissionRecord.by_agent)


def _is_submitted(*how: ColumnElement[bool]) -> ColumnElement[bool]:
    return (
        exists()
        .where(
            SubmissionRecord.account_id == _APPLICATION.account_id,
            SubmissionRecord.posting_id == _APPLICATION.posting_id,
            *how,
        )
        .correlate(_APPLICATION)
    )


def _open_questions(settled: Sequence[SettledQuestion]) -> set[str]:
    return {one.outcome.question_id for one in settled if isinstance(one.outcome, ForThePerson)}


async def read_answers(session: AsyncSession, application_id: UUID) -> tuple[SettledQuestion, ...]:
    answers = await session.execute(
        select(_ANSWER.outcome, _ANSWER.facts_key, _ANSWER.counts_until).where(
            _ANSWER.application_id == application_id
        )
    )
    return tuple(SettledQuestion.model_validate(row) for row in answers.mappings())


async def _end_claim(session: AsyncSession, claim: ApplicationClaim, **outcome: object) -> None:
    """Writes nothing when a newer claim, known by its other lease end, has taken over."""
    await session.execute(
        update(_APPLICATION)
        .where(
            _APPLICATION.id == claim.application_id,
            _APPLICATION.leased_until == claim.leased_until,
        )
        .values(leased_until=None, updated_at=func.now(), **outcome)
    )


async def _keep_answers(
    session: AsyncSession, application_id: UUID, settled: Sequence[SettledQuestion]
) -> None:
    await session.execute(
        delete(_ANSWER).where(
            _ANSWER.application_id == application_id,
            _ANSWER.question_id.not_in([one.outcome.question_id for one in settled]),
        )
    )
    await _write_answers(session, application_id, settled)


async def _write_answers(
    session: AsyncSession, application_id: UUID, settled: Sequence[SettledQuestion]
) -> None:
    if not settled:
        return
    statement = insert(_ANSWER).values(
        [
            {
                "application_id": application_id,
                "question_id": one.outcome.question_id,
                "outcome": one.outcome.model_dump(mode="json"),
                "facts_key": one.facts_key,
                "counts_until": one.counts_until,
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
                "counts_until": statement.excluded.counts_until,
            },
        )
    )


def is_due(basis_key: ColumnElement[str] | str) -> ColumnElement[bool]:
    today = cast(func.timezone("UTC", func.clock_timestamp()), Date)
    has_an_answer_of_the_past = exists().where(
        _ANSWER.application_id == _APPLICATION.id, _ANSWER.counts_until < today
    )
    return or_(
        _APPLICATION.next_step_at <= func.clock_timestamp(),
        and_(
            _APPLICATION.next_step_at.is_(None),
            or_(_APPLICATION.basis_key.is_distinct_from(basis_key), has_an_answer_of_the_past),
        ),
    )


async def read_given_key(session: AsyncSession, account_id: UUID) -> str:
    """Of the answers given for all jobs. Whoever changes them after it has the account locked."""
    key = select(_given_key(AccountRecord.id)).where(AccountRecord.id == account_id)
    return (await session.scalars(key)).one()


async def stay_up_to_date(
    session: AsyncSession, application_id: UUID, *, given_before: str
) -> None:
    """After answers given for all jobs came from this very application. Whatever else has changed
    since it was prepared still counts, as the one statement sees both at the same moment."""
    before = basis_key(_APPLICATION.account_id, given=literal(given_before))
    await session.execute(
        update(_APPLICATION)
        .where(_APPLICATION.id == application_id, _APPLICATION.basis_key == before)
        .values(basis_key=basis_key(_APPLICATION.account_id))
    )


def basis_key(
    account_id: InstrumentedAttribute[UUID], *, given: ColumnElement[str] | None = None
) -> ColumnElement[str]:
    """Changes with every confirmed fact, every answer given for all jobs, the resume, the email
    address and the rules by which questions are answered."""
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
    account = aliased(AccountRecord)
    email = (
        select(account.email)
        .where(account.id == account_id)
        .correlate_except(account)
        .scalar_subquery()
    )
    kept = _given_key(account_id) if given is None else given
    parts = (literal(ANSWERING_RULES), facts, kept, resume, email)
    return func.md5(func.concat_ws("\n", *(func.coalesce(one, "") for one in parts)), type_=Text)


def _given_key(account_id: InstrumentedAttribute[UUID]) -> ColumnElement[str]:
    kept = func.concat(
        GivenAnswerRecord.question_key,
        cast(GivenAnswerRecord.value, Text),
        GivenAnswerRecord.facts_key,
        cast(GivenAnswerRecord.counts_until, Text),
    )
    all_kept = func.string_agg(
        kept, aggregate_order_by(literal("\n"), GivenAnswerRecord.question_key)
    )
    return (
        select(func.md5(func.coalesce(all_kept, ""), type_=Text))
        .where(GivenAnswerRecord.account_id == account_id)
        .correlate_except(GivenAnswerRecord)
        .scalar_subquery()
    )
