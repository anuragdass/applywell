"""The applications of a person: where each stands, and what the person answers themselves."""

from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from uuid import UUID

from applywell.db import applications
from applywell.db.connection import Database
from applywell.db.given_answers import (
    forget_given_answer,
    keep_given_answer,
    list_given_answers,
)
from applywell.db.profile_facts import list_confirmed_facts
from applywell.db.submission_guard import has_begun
from applywell.db.submissions import approve
from applywell.schemas.application_answers import (
    Answered,
    GivenAnswer,
    LeftEmpty,
    PersonAnswer,
    QuestionOutcome,
)
from applywell.schemas.application_forms import Question
from applywell.schemas.applications import StoredApplication, WantedApplication, WantedJob
from applywell.schemas.profile import ConfirmedFact
from applywell.services.application_answers import (
    JobAsked,
    answer_to_keep,
    question_key,
    state_of,
    with_facts_keys,
)


class ApplicationNotFoundError(Exception):
    pass


class ApplicationSentError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class SettledView:
    question: Question
    outcome: QuestionOutcome = field(repr=False)
    facts: tuple[ConfirmedFact, ...] = field(repr=False)
    counts_elsewhere: bool
    """Whether an answer of the person can be used where another form asks the same."""


@dataclass(frozen=True, slots=True)
class ApplicationView:
    wanted: WantedApplication
    questions: tuple[SettledView, ...] = field(repr=False)
    unreadable: tuple[str | None, ...] = ()
    """The labels of needed questions that cannot be read."""


async def list_applications(
    account_id: UUID, *, database: Database
) -> tuple[WantedApplication, ...]:
    async with database.unit_of_work() as session:
        return await applications.list_wanted(session, account_id)


async def read_application(
    account_id: UUID, posting_id: UUID, *, database: Database
) -> ApplicationView:
    async with database.consistent_reads() as session:
        wanted = await applications.list_wanted(session, account_id, only=posting_id)
        if not wanted:
            raise ApplicationNotFoundError
        stored = await applications.find_application(
            session, WantedJob(account_id=account_id, posting_id=posting_id)
        )
        facts = await list_confirmed_facts(session, account_id)
    if stored is None:
        return ApplicationView(wanted[0], ())
    return ApplicationView(
        wanted[0],
        _views(stored, facts),
        tuple(one.label for one in stored.form.unreadable if one.required is not False),
    )


async def answer_questions(
    job: WantedJob,
    answers: Mapping[str, PersonAnswer | None],
    *,
    for_all_jobs: AbstractSet[str],
    database: Database,
) -> None:
    """None leaves a question empty. Answers for all jobs count wherever the same is asked."""
    async with database.unit_of_work() as session:
        stored = await applications.find_application(session, job, to_change=True)
        if stored is None:
            raise ApplicationNotFoundError
        if await has_begun(session, job.account_id, job.posting_id):
            raise ApplicationSentError
        given = {
            question.id: _said(question, answers[question.id])
            for question in stored.form.questions
            if question.id in answers
        }
        before = {one.outcome.question_id: one.outcome for one in stored.settled}
        outcomes = tuple((before | given).values())
        state = "preparing" if stored.state == "preparing" else state_of(stored.form, outcomes)
        await applications.change_answers(
            session,
            job,
            stored.application_id,
            with_facts_keys(tuple(given.values()), ()),
            state,
        )
        for question in stored.form.questions:
            answer = answers.get(question.id)
            asked = JobAsked.at(stored.company, stored.locations)
            if answer is None or question.id not in for_all_jobs:
                continue
            if kept := answer_to_keep(question, answer, asked):
                await keep_given_answer(session, job.account_id, kept)


async def approve_application(job: WantedJob, *, database: Database) -> bool:
    """False when it cannot be sent as it stands, or is approved already."""
    async with database.unit_of_work() as session:
        return await approve(session, job)


async def list_answers_for_all_jobs(
    account_id: UUID, *, database: Database
) -> tuple[GivenAnswer, ...]:
    async with database.unit_of_work() as session:
        return await list_given_answers(session, account_id)


async def forget_answer_for_all_jobs(account_id: UUID, key: str, *, database: Database) -> None:
    async with database.unit_of_work() as session:
        await forget_given_answer(session, account_id, key)


def _said(question: Question, answer: PersonAnswer | None) -> Answered | LeftEmpty:
    if answer is None:
        return LeftEmpty(question_id=question.id, by_the_person=True)
    return Answered(question_id=question.id, value=answer, origin="person")


def _views(stored: StoredApplication, facts: tuple[ConfirmedFact, ...]) -> tuple[SettledView, ...]:
    outcomes = {one.outcome.question_id: one.outcome for one in stored.settled}
    asked = JobAsked.at(stored.company, stored.locations)
    return tuple(
        SettledView(
            question=question,
            outcome=outcome,
            facts=_used(outcome, facts),
            counts_elsewhere=question_key(question, asked) is not None,
        )
        for question in stored.form.questions
        if question.kind != "hidden" and (outcome := outcomes.get(question.id))
    )


def _used(outcome: QuestionOutcome, facts: tuple[ConfirmedFact, ...]) -> tuple[ConfirmedFact, ...]:
    cited = outcome.fact_ids if isinstance(outcome, Answered) else ()
    return tuple(fact for fact in facts if fact.id in cited)
