"""Answers a question from the profile alone, where the profile leaves no doubt."""

from collections.abc import Iterator, Sequence
from uuid import UUID

from applywell.schemas.application_answers import Answered, AnswerValue, ChoiceAnswer, TextAnswer
from applywell.schemas.application_forms import Question
from applywell.schemas.profile import ConfirmedFact, Residence
from applywell.services.application_answers.settled_questions import (
    FoundOnOwnPage,
    LivesIn,
    Settles,
)
from applywell.services.application_answers.wording import plain_words
from applywell.services.places import home_spellings, place_words

type _Settled = tuple[Settles, tuple[UUID, ...]]


def answer_from_profile(
    question: Question, facts: Sequence[ConfirmedFact], *, company: str | None
) -> Answered | None:
    # A description can turn the question into a narrower one.
    if plain_words(question.description):
        return None
    asked = plain_words(question.label)
    for settles, fact_ids in _what_is_settled(facts, company):
        if value := _value(question, asked, settles):
            return Answered(
                question_id=question.id, value=value, origin="profile", fact_ids=fact_ids
            )
    return None


def _value(question: Question, asked: str, settles: Settles) -> AnswerValue | None:
    is_true = settles.is_true(asked)
    match question.kind:
        case "short_text":
            said = "Yes" if is_true else settles.says(asked)
            return TextAnswer(text=said) if said else None
        case "yes_no" | "single_choice":
            fitting = [
                choice
                for choice in question.choices
                if not choice.takes_free_text
                and (
                    plain_words(choice.label) == "yes"
                    if is_true
                    else settles.is_named(asked, choice.label)
                )
            ]
            return ChoiceAnswer(choice_ids=(fitting[0].id,)) if len(fitting) == 1 else None
        case _:
            return None


def _what_is_settled(facts: Sequence[ConfirmedFact], company: str | None) -> Iterator[_Settled]:
    yield FoundOnOwnPage(company), ()
    for fact in facts:
        if isinstance(fact.value, Residence):
            yield LivesIn(place_words(fact.value), home_spellings(fact.value)), (fact.id,)
