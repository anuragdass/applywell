"""What is still open on a form, and what stays from the last time it was gone through."""

import hashlib
from collections.abc import Mapping, Sequence
from datetime import date
from uuid import UUID

from applywell.schemas.application_answers import (
    Answered,
    ForTheModel,
    ForThePerson,
    LeftEmpty,
    QuestionOutcome,
    Suggestion,
    TextAnswer,
)
from applywell.schemas.application_forms import ApplicationForm, Question
from applywell.schemas.applications import ApplicationBasis, ApplicationState, SettledQuestion
from applywell.schemas.profile import ConfirmedFact
from applywell.services.application_answers.contact import (
    asks_for_the_resume,
    takes_text_instead,
)
from applywell.services.application_answers.given_before import (
    basis_of,
    last_day_in_its_application,
    question_key,
)
from applywell.services.application_answers.kept_with_facts import facts_key
from applywell.services.application_answers.work_permission import JobAsked


def keep_settled(
    outcomes: Sequence[QuestionOutcome], basis: ApplicationBasis, *, today: date
) -> tuple[QuestionOutcome, ...]:
    """What the person said stays while their profile says what it said then. The model is asked
    once about a question, unless the facts of its suggestion have changed."""
    questions = {question.id: question for question in basis.form.questions}
    before = {one.outcome.question_id: one for one in basis.settled}
    job = JobAsked.at(basis.company, basis.locations)
    return tuple(
        kept.outcome
        if (kept := before.get(outcome.question_id))
        and (
            _still_stands(kept, questions[outcome.question_id], job, basis.facts, today)
            if is_of_the_person(kept.outcome)
            else isinstance(outcome, ForTheModel)
            and isinstance(kept.outcome, ForThePerson | LeftEmpty)
            and is_backed_by(basis.facts, kept)
        )
        else outcome
        for outcome in outcomes
    )


def needs_a_look(outcomes: Sequence[QuestionOutcome], basis: ApplicationBasis) -> bool:
    """Whether the profile has changed since the person gave an answer of which it is not known what
    it goes with."""
    questions = {question.id: question for question in basis.form.questions}
    before = {one.outcome.question_id: one for one in basis.settled}
    job, whole_profile = JobAsked.at(basis.company, basis.locations), facts_key(None, basis.facts)
    return any(
        _is_an_answer_of_the_person(outcome)
        and before[outcome.question_id].facts_key != whole_profile
        and basis_of(questions[outcome.question_id], job) is None
        for outcome in outcomes
    )


def settle_for_the_person(
    question: Question,
    outcome: Answered | LeftEmpty,
    job: JobAsked,
    facts: Sequence[ConfirmedFact],
    *,
    today: date,
) -> SettledQuestion:
    """What the person has just said, with what it goes with."""
    goes_with = basis_of(question, job)
    until = None
    if isinstance(outcome, Answered):
        until = last_day_in_its_application(question, outcome.value, job, facts, today)
        # An earliest day to start can have passed before the application is sent.
        if question.kind == "date" and (day := _that_day_if_ahead(outcome, today)):
            until = min(day, until)
    return SettledQuestion(
        outcome=outcome, facts_key=facts_key(goes_with, facts), counts_until=until
    )


def is_of_the_person(outcome: QuestionOutcome) -> bool:
    match outcome:
        case Answered(origin=origin):
            return origin == "person"
        case LeftEmpty(by_the_person=chosen):
            return chosen
        case _:
            return False


def is_backed_by(facts: Sequence[ConfirmedFact], settled: SettledQuestion) -> bool:
    """Not once the profile says something else than what was taken from it. What the person has
    said in their own words is not taken from it."""
    match settled.outcome:
        case Answered(origin="person" | "given_before") | LeftEmpty(by_the_person=True):
            return True
        case outcome:
            return _facts_key(outcome, facts) == settled.facts_key


def fact_ids_of(outcome: QuestionOutcome) -> tuple[UUID, ...]:
    match outcome:
        case Answered(fact_ids=fact_ids):
            return fact_ids
        case ForThePerson(suggestion=Suggestion(fact_ids=fact_ids)):
            return fact_ids
        case LeftEmpty(suggestion=Suggestion(fact_ids=fact_ids)):
            return fact_ids
        case _:
            return ()


def questions_for_the_model(
    form: ApplicationForm, outcomes: Sequence[QuestionOutcome]
) -> tuple[Question, ...]:
    waiting = {one.question_id for one in outcomes if isinstance(one, ForTheModel)}
    return tuple(question for question in form.questions if question.id in waiting)


def leave_the_rest(
    form: ApplicationForm,
    outcomes: Sequence[QuestionOutcome],
    suggested: Mapping[str, Suggestion],
) -> tuple[QuestionOutcome, ...]:
    """The person answers it, or it stays empty where it may, with what the model suggests."""
    required = {question.id for question in form.questions if question.required}
    return tuple(
        _unanswered(outcome.question_id, required, suggested.get(outcome.question_id))
        if isinstance(outcome, ForTheModel)
        else outcome
        for outcome in outcomes
    )


def state_of(form: ApplicationForm, outcomes: Sequence[QuestionOutcome]) -> ApplicationState:
    if any(question.required is not False for question in form.unreadable):
        return "cannot_continue"
    open_to_the_person = {one.question_id for one in outcomes if isinstance(one, ForThePerson)}
    asked = [question for question in form.questions if question.id in open_to_the_person]
    if not all(_can_be_answered(question) for question in asked):
        return "cannot_continue"
    if any(isinstance(outcome, ForTheModel) for outcome in outcomes):
        return "preparing"
    return "needs_you" if asked else "ready"


def settled_questions(
    outcomes: Sequence[QuestionOutcome], basis: ApplicationBasis
) -> tuple[SettledQuestion, ...]:
    """With what each goes with, and for how long an answer that was given before still counts."""
    questions = {question.id: question for question in basis.form.questions}
    before = {one.outcome.question_id: one for one in basis.settled}
    given = {one.question_key: one.counts_until for one in basis.given}
    job = JobAsked.at(basis.company, basis.locations)
    settled: list[SettledQuestion] = []
    for outcome in outcomes:
        question, until = questions[outcome.question_id], None
        key = _facts_key(outcome, basis.facts)
        if is_of_the_person(outcome):
            key = facts_key(basis_of(question, job), basis.facts)
            until = before[outcome.question_id].counts_until
        elif isinstance(outcome, Answered) and outcome.origin == "given_before":
            until = given.get(question_key(question, job) or "")
        settled.append(SettledQuestion(outcome=outcome, facts_key=key, counts_until=until))
    return tuple(settled)


def _still_stands(
    settled: SettledQuestion,
    question: Question,
    job: JobAsked,
    facts: Sequence[ConfirmedFact],
    today: date,
) -> bool:
    """One without a last day, or that was to count for longer than it would now, was given while
    other rules held."""
    if not isinstance(settled.outcome, Answered):
        return True
    latest = last_day_in_its_application(question, settled.outcome.value, job, facts, today)
    if settled.counts_until is None or not today <= settled.counts_until <= latest:
        return False
    goes_with = basis_of(question, job)
    return goes_with is None or settled.facts_key == facts_key(goes_with, facts)


def _is_an_answer_of_the_person(outcome: QuestionOutcome) -> bool:
    return isinstance(outcome, Answered) and outcome.origin == "person"


def _that_day_if_ahead(outcome: Answered, today: date) -> date | None:
    if not isinstance(outcome.value, TextAnswer):
        return None
    day = date.fromisoformat(outcome.value.text)
    return day if day >= today else None


def _can_be_answered(question: Question) -> bool:
    if question.kind == "file":
        return asks_for_the_resume(question) or takes_text_instead(question)
    return question.kind != "unsupported"


def _unanswered(
    question_id: str, required: set[str], suggestion: Suggestion | None
) -> ForThePerson | LeftEmpty:
    if question_id in required:
        return ForThePerson(question_id=question_id, suggestion=suggestion)
    return LeftEmpty(question_id=question_id, suggestion=suggestion)


def _facts_key(outcome: QuestionOutcome, facts: Sequence[ConfirmedFact]) -> str:
    used = set(fact_ids_of(outcome))
    said = sorted(f"{fact.id} {fact.value.model_dump_json()}" for fact in facts if fact.id in used)
    return hashlib.sha256("\n".join(said).encode()).hexdigest()
