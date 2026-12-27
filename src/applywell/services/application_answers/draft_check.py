"""What code refuses in an answer of the model, before anything else is asked about it."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from applywell.schemas.application_answers import AnswerValue, ChoiceAnswer, TextAnswer
from applywell.schemas.application_forms import Choice, Question
from applywell.schemas.form_draft import DraftedAnswer
from applywell.services.application_answers.form_text import CHOOSING, lists_its_choices
from applywell.services.application_answers.known_facts import KnownFact
from applywell.services.application_answers.wording import plain_words

_MOST_CHARACTERS: Final = {"short_text": 200, "long_text": 1500}
_NUMBER: Final = re.compile(r"\d+(?:[.,]\d+)*")
_SENTENCE_START: Final = re.compile(r"(?:^|[.!?:]\s+|\n\s*)[\"'(]*([^\W\d_]+)")
_NAME: Final = re.compile(r"\w*[A-Z]\w*(?:[+#]+)?")
_NO: Final = (["no"], ["not"], ["none"], ["never"])
_FIRST_PERSON: Final = frozenset(("i", "im", "ive", "id", "ill"))


@dataclass(frozen=True, slots=True)
class ProposedAnswer:
    question: Question
    value: AnswerValue
    facts: tuple[KnownFact, ...]
    words: str
    """The answer as a person would read it."""


def check_draft(
    question: Question, draft: DraftedAnswer, known: Sequence[KnownFact]
) -> ProposedAnswer | None:
    numbers = tuple(dict.fromkeys(draft.facts))
    if not draft.known or not numbers or not all(1 <= one <= len(known) for one in numbers):
        return None
    facts = tuple(known[number - 1] for number in numbers)
    if question.kind in CHOOSING:
        choices = _taken(question, draft)
        if not choices or _says_no_without_proof(choices, facts):
            return None
        value = ChoiceAnswer(choice_ids=tuple(choice.id for choice in choices))
        return ProposedAnswer(question, value, facts, "; ".join(one.label for one in choices))
    if not _fits(draft.text, question) or not _is_proven_word_for_word(draft.text, facts):
        return None
    return ProposedAnswer(question, TextAnswer(text=draft.text), facts, draft.text)


def _says_no_without_proof(choices: Sequence[Choice], facts: Sequence[KnownFact]) -> bool:
    says_no = any(plain_words(choice.label).split()[:1] in _NO for choice in choices)
    return says_no and not any(fact.rules_out for fact in facts)


def _taken(question: Question, draft: DraftedAnswer) -> tuple[Choice, ...]:
    taken = (
        _numbered(question, draft.choices)
        if lists_its_choices(question)
        else _named(question, draft.text)
    )
    several = question.kind == "multiple_choice"
    if (len(taken) > 1 and not several) or any(choice.takes_free_text for choice in taken):
        return ()
    return taken


def _numbered(question: Question, numbers: Sequence[int]) -> tuple[Choice, ...]:
    once = tuple(dict.fromkeys(numbers))
    if not all(1 <= one <= len(question.choices) for one in once):
        return ()
    return tuple(question.choices[one - 1] for one in once)


def _named(question: Question, name: str) -> tuple[Choice, ...]:
    wanted = plain_words(name)
    found = tuple(one for one in question.choices if wanted and plain_words(one.label) == wanted)
    return found if len(found) == 1 else ()


def _fits(text: str, question: Question) -> bool:
    one_line = question.kind == "long_text" or "\n" not in text
    return bool(text) and len(text) <= _MOST_CHARACTERS[question.kind] and one_line


def _is_proven_word_for_word(text: str, facts: Sequence[KnownFact]) -> bool:
    """Every number and every name in the answer stands in the facts it rests on."""
    source = " ".join(fact.whole_text for fact in facts)
    if not set(_NUMBER.findall(text)) <= set(_NUMBER.findall(source)):
        return False
    written = set(plain_words(source).split())
    starts = {match.start(1) for match in _SENTENCE_START.finditer(text)}
    return all(
        set(plain_words(name.group()).split()) <= written | _FIRST_PERSON
        for name in _NAME.finditer(text)
        if name.start() not in starts or name.group()[1:].casefold() != name.group()[1:]
    )
