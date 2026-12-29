"""What is still open on a form, and what stays from the last time it was gone through."""

import hashlib
from collections.abc import Mapping, Sequence
from uuid import UUID

from applywell.schemas.application_answers import (
    Answered,
    ForTheModel,
    ForThePerson,
    LeftEmpty,
    QuestionOutcome,
    Suggestion,
)
from applywell.schemas.application_forms import ApplicationForm, Question
from applywell.schemas.applications import ApplicationState, SettledQuestion
from applywell.schemas.profile import ConfirmedFact
from applywell.services.application_answers.contact import (
    asks_for_the_resume,
    takes_text_instead,
)


def keep_settled(
    outcomes: Sequence[QuestionOutcome],
    settled: Sequence[SettledQuestion],
    facts: Sequence[ConfirmedFact],
) -> tuple[QuestionOutcome, ...]:
    """What the person said stays. The model is asked once about a question, unless the facts of its
    suggestion have changed."""
    before = {one.outcome.question_id: one for one in settled}
    return tuple(
        kept.outcome
        if (kept := before.get(outcome.question_id))
        and (
            is_of_the_person(kept.outcome)
            or (isinstance(outcome, ForTheModel) and _still_holds(kept, facts))
        )
        else outcome
        for outcome in outcomes
    )


def is_of_the_person(outcome: QuestionOutcome) -> bool:
    match outcome:
        case Answered(origin=origin):
            return origin == "person"
        case LeftEmpty(by_the_person=chosen):
            return chosen
        case _:
            return False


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


def with_facts_keys(
    outcomes: Sequence[QuestionOutcome], facts: Sequence[ConfirmedFact]
) -> tuple[SettledQuestion, ...]:
    return tuple(
        SettledQuestion(outcome=outcome, facts_key=_facts_key(outcome, facts))
        for outcome in outcomes
    )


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


def _still_holds(settled: SettledQuestion, facts: Sequence[ConfirmedFact]) -> bool:
    match settled.outcome:
        case ForThePerson() | LeftEmpty() as outcome:
            return _facts_key(outcome, facts) == settled.facts_key
        case _:
            return False


def _facts_key(outcome: QuestionOutcome, facts: Sequence[ConfirmedFact]) -> str:
    used = set(fact_ids_of(outcome))
    said = sorted(f"{fact.id} {fact.value.model_dump_json()}" for fact in facts if fact.id in used)
    return hashlib.sha256("\n".join(said).encode()).hexdigest()
