"""The applications of a person: where each stands, and what the person answers themselves."""

import hashlib
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from datetime import date
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db import applications, submissions
from applywell.db.accounts import require_account
from applywell.db.autopilot import approve_for_the_person
from applywell.db.connection import Database
from applywell.db.events import publish_event
from applywell.db.given_answers import (
    forget_given_answer,
    keep_given_answer,
    list_given_answers,
)
from applywell.db.job_decisions import hold_decision
from applywell.db.posting_readings import read_requirements
from applywell.db.profile_facts import list_confirmed_facts
from applywell.db.submission_guard import has_begun
from applywell.schemas.application_answers import (
    Answered,
    GivenAnswer,
    LeftEmpty,
    PersonAnswer,
    QuestionOutcome,
    ResumeAnswer,
)
from applywell.schemas.application_forms import ApplicationForm, Question
from applywell.schemas.applications import (
    SettledQuestion,
    StoredApplication,
    WantedApplication,
    WantedJob,
)
from applywell.schemas.autopilot import CompanyLimit
from applywell.schemas.events import ProfileChanged
from applywell.schemas.fitted_resumes import FittedResume
from applywell.schemas.profile import ConfirmedFact
from applywell.schemas.resume_document import ResumeDocument
from applywell.services.application_answers import (
    JobAsked,
    answer_to_keep,
    fact_ids_of,
    facts_key,
    is_backed_by,
    question_key,
    settle_for_the_person,
    state_of,
    still_counts,
)
from applywell.services.fitted_resume import source_key


class ApplicationNotFoundError(Exception):
    pass


class ApplicationSentError(Exception):
    pass


class ProfileChangedError(Exception):
    """The person answered beside a profile that says something else by now."""


@dataclass(frozen=True, slots=True)
class AnswersGiven:
    values: Mapping[str, PersonAnswer | None] = field(repr=False)
    """By question. None leaves it empty."""
    today: date
    profile_version: str
    """Of the profile as it was when they were asked."""
    for_all_jobs: AbstractSet[str] = frozenset()
    """The questions whose answers count wherever the same is asked."""


@dataclass(frozen=True, slots=True)
class AnswerForAllJobs:
    given: GivenAnswer = field(repr=False)
    still_counts: bool
    """Not once the profile says something else than when it was given, or too long ago."""


@dataclass(frozen=True, slots=True)
class SettledView:
    question: Question
    outcome: QuestionOutcome = field(repr=False)
    facts: tuple[ConfirmedFact, ...] = field(repr=False)
    counts_elsewhere: bool
    """Whether an answer of the person can be used where another form asks the same."""
    is_backed: bool = True
    """Not once the profile says something else than what this was taken from."""


@dataclass(frozen=True, slots=True)
class ApplicationView:
    wanted: WantedApplication
    questions: tuple[SettledView, ...] = field(repr=False)
    unreadable: tuple[str | None, ...] = ()
    """The labels of needed questions that cannot be read."""
    sent_resume: str | None = field(default=None, repr=False)
    finished_by_hand: bool = False
    fitted: FittedResume | None = field(default=None, repr=False)
    fitted_is_current: bool = False
    """Not once the profile says something else that a resume can say, until it is made again."""
    post_was_read: bool = False
    """Whether it is known what the job asks for."""
    can_fit_the_resume: bool = False
    written_resume: ResumeDocument | None = field(default=None, repr=False)
    """The one that was sent, when it was written for this application."""
    profile_version: str = ""
    """Empty once it is sent, since no answer can be given then."""

    @property
    def version(self) -> str:
        """Another one as soon as anything that was shown is out of date."""
        said = [
            self.wanted.model_dump_json(),
            self.profile_version,
            *(one.outcome.model_dump_json() for one in self.questions),
            self.fitted.model_dump_json() if self.fitted else "",
        ]
        return hashlib.sha256("\n".join(said).encode()).hexdigest()[:32]


async def list_applications(
    account_id: UUID, *, database: Database
) -> tuple[WantedApplication, ...]:
    async with database.unit_of_work() as session:
        return await applications.list_wanted(session, account_id)


async def list_with_one_read(
    account_id: UUID,
    choose: Callable[[Sequence[WantedApplication]], WantedApplication | None],
    *,
    database: Database,
) -> tuple[tuple[WantedApplication, ...], ApplicationView | None]:
    """Both as of one moment, so that the one read stands where the list says it does."""
    async with database.consistent_reads() as session:
        listed = await applications.list_wanted(session, account_id)
        chosen = choose(listed)
        if chosen is None:
            return listed, None
        job = WantedJob(account_id=account_id, posting_id=chosen.posting_id)
        return listed, await view_application(session, job)


async def read_application(
    account_id: UUID, posting_id: UUID, *, database: Database
) -> ApplicationView:
    job = WantedJob(account_id=account_id, posting_id=posting_id)
    async with database.consistent_reads() as session:
        return await view_application(session, job)


async def answer_questions(
    job: WantedJob,
    answers: AnswersGiven,
    *,
    database: Database,
    company_limit: CompanyLimit,
) -> bool:
    """Whether every answer that was to count for all jobs is one that can."""
    counts_for_all = True
    async with database.unit_of_work() as session:
        await require_account(session, job.account_id, one_at_a_time=True)
        stored = await applications.find_application(session, job, to_change=True)
        if stored is None:
            raise ApplicationNotFoundError
        if await has_begun(session, job.account_id, job.posting_id):
            raise ApplicationSentError
        facts = await list_confirmed_facts(session, job.account_id)
        if facts_key(None, facts) != answers.profile_version:
            raise ProfileChangedError
        asked = JobAsked.at(stored.company, stored.locations)
        given = {
            question.id: settle_for_the_person(
                question,
                _said(question, answers.values[question.id]),
                asked,
                facts,
                today=answers.today,
            )
            for question in stored.form.questions
            if question.id in answers.values
        }
        before = {one.outcome.question_id: one for one in stored.settled}
        outcomes = tuple(one.outcome for one in (before | given).values())
        state = "preparing" if stored.state == "preparing" else state_of(stored.form, outcomes)
        await applications.change_answers(
            session,
            job,
            stored.application_id,
            tuple(given.values()),
            state,
        )
        given_before = await applications.read_given_key(session, job.account_id)
        for question in stored.form.questions:
            answer = answers.values.get(question.id)
            if answer is None or question.id not in answers.for_all_jobs:
                continue
            if kept := answer_to_keep(question, answer, asked, facts, today=answers.today):
                await keep_given_answer(session, job.account_id, kept)
            else:
                counts_for_all = False
        await applications.stay_up_to_date(
            session, stored.application_id, given_before=given_before
        )
        if state == "ready":
            await approve_for_the_person(session, job, company_limit)
    return counts_for_all


async def approve_application(
    job: WantedJob, *, seen: str, attended: bool = False, database: Database
) -> bool:
    """False when it is not what the person saw any more, or cannot be sent as it stands."""
    async with database.unit_of_work() as session:
        view = await view_application(session, job, to_change=True)
        return view.version == seen and await submissions.approve(session, job, attended=attended)


async def withdraw_approval(job: WantedJob, *, database: Database) -> bool:
    async with database.unit_of_work() as session:
        return await submissions.take_back(session, job, "approved")


async def find_attended_submission(job: WantedJob, *, database: Database) -> UUID | None:
    """The one whose page is open for the person, or is opened next."""
    async with database.unit_of_work() as session:
        return await submissions.find_attended(session, job)


async def settle_unconfirmed(job: WantedJob, *, arrived: bool, database: Database) -> bool:
    async with database.unit_of_work() as session:
        return await submissions.settle_unconfirmed(session, job, arrived=arrived)


async def record_applied_by_hand(job: WantedJob, *, database: Database) -> bool:
    async with database.unit_of_work() as session:
        await require_account(session, job.account_id, one_at_a_time=True)
        await hold_decision(session, job.account_id, job.posting_id)
        if not await applications.list_wanted(session, job.account_id, only=job.posting_id):
            raise ApplicationNotFoundError
        return await submissions.record_applied_by_hand(session, job)


async def forget_applied_by_hand(job: WantedJob, *, database: Database) -> bool:
    async with database.unit_of_work() as session:
        return await submissions.take_back(session, job, "by_hand")


async def list_answers_for_all_jobs(
    account_id: UUID, *, today: date, database: Database
) -> tuple[AnswerForAllJobs, ...]:
    async with database.unit_of_work() as session:
        given = await list_given_answers(session, account_id)
        facts = await list_confirmed_facts(session, account_id)
    return tuple(AnswerForAllJobs(one, still_counts(one, facts, today=today)) for one in given)


async def forget_answer_for_all_jobs(account_id: UUID, key: str, *, database: Database) -> None:
    async with database.unit_of_work() as session:
        await require_account(session, account_id, one_at_a_time=True)
        await forget_given_answer(session, account_id, key)
        await publish_event(session, account_id, ProfileChanged())


async def view_application(
    session: AsyncSession, job: WantedJob, *, to_change: bool = False
) -> ApplicationView:
    stored = await applications.find_application(session, job, to_change=to_change)
    wanted = await applications.list_wanted(session, job.account_id, only=job.posting_id)
    if not wanted:
        raise ApplicationNotFoundError
    post_was_read = bool(await read_requirements(session, [job.posting_id]))
    if sent := await submissions.find_what_was_sent(session, job):
        return ApplicationView(
            wanted[0],
            _views(sent.form, sent.settled, sent.facts),
            sent_resume=sent.resume_name,
            finished_by_hand=sent.finished_by_hand,
            written_resume=sent.written_resume,
            post_was_read=post_was_read,
        )
    if stored is None:
        return ApplicationView(wanted[0], (), post_was_read=post_was_read)
    asked = JobAsked.at(stored.company, stored.locations)
    facts = await list_confirmed_facts(session, job.account_id)
    return ApplicationView(
        wanted[0],
        _views(stored.form, stored.settled, facts, asked),
        tuple(one.label for one in stored.form.unreadable if one.required is not False),
        fitted=stored.fitted,
        fitted_is_current=stored.fitted is not None
        and stored.fitted.made_from == source_key(stored.email, facts),
        post_was_read=post_was_read,
        can_fit_the_resume=post_was_read and _sends_the_resume(stored),
        profile_version=facts_key(None, facts),
    )


def _sends_the_resume(stored: StoredApplication) -> bool:
    return stored.state == "ready" and any(
        isinstance(one.outcome, Answered) and isinstance(one.outcome.value, ResumeAnswer)
        for one in stored.settled
    )


def _said(question: Question, answer: PersonAnswer | None) -> Answered | LeftEmpty:
    if answer is None:
        return LeftEmpty(question_id=question.id, by_the_person=True)
    return Answered(question_id=question.id, value=answer, origin="person")


def _views(
    form: ApplicationForm,
    settled: Sequence[SettledQuestion],
    facts: tuple[ConfirmedFact, ...],
    asked: JobAsked | None = None,
) -> tuple[SettledView, ...]:
    """Without the job that asked, no answer is for another one: it can no longer be changed."""
    by_question = {one.outcome.question_id: one for one in settled}
    return tuple(
        SettledView(
            question=question,
            outcome=one.outcome,
            facts=_used(one.outcome, facts),
            counts_elsewhere=asked is not None and question_key(question, asked) is not None,
            is_backed=is_backed_by(facts, one),
        )
        for question in form.questions
        if question.kind != "hidden" and (one := by_question.get(question.id))
    )


def _used(outcome: QuestionOutcome, facts: tuple[ConfirmedFact, ...]) -> tuple[ConfirmedFact, ...]:
    cited = fact_ids_of(outcome)
    return tuple(fact for fact in facts if fact.id in cited)
