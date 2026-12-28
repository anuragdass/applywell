"""What code refuses in an answer of the model, before anything else is asked about it."""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import zip_longest
from typing import Final

from applywell.schemas.application_answers import AnswerValue, ChoiceAnswer, TextAnswer
from applywell.schemas.application_forms import Choice, Question
from applywell.schemas.form_draft import DraftedAnswer
from applywell.services.application_answers.form_text import CHOOSING, lists_its_choices
from applywell.services.application_answers.known_facts import KnownFact
from applywell.services.application_answers.wording import plain_words
from applywell.services.quoting.word_proof import adds_a_number_or_name

_MOST_CHARACTERS: Final = {"short_text": 200, "long_text": 1500}
_NO: Final = re.compile(
    r"0|zero|no|non|none|nope|n|na|nil|not|nothing|nobody|never|neither|nor|without|yet|false"
    r"|(?:ai|are|ca|could|did|do|does|had|has|have|is|was|were|wo|would)nt|cannot|less|fewer"
    r"|lack|lacks|lacking|unable|unfamiliar"
)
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
    answer = (
        _chosen(question, draft, facts)
        if question.kind in CHOOSING
        else _written(question, draft, facts)
    )
    if answer is None or _says_no_without_proof(answer):
        return None
    return answer


def _chosen(
    question: Question, draft: DraftedAnswer, facts: tuple[KnownFact, ...]
) -> ProposedAnswer | None:
    choices = _taken(question, draft)
    if not choices:
        return None
    value = ChoiceAnswer(choice_ids=tuple(choice.id for choice in choices))
    return ProposedAnswer(question, value, facts, "; ".join(one.label for one in choices))


def _written(
    question: Question, draft: DraftedAnswer, facts: tuple[KnownFact, ...]
) -> ProposedAnswer | None:
    if not _fits(draft.text, question) or not _is_proven_word_for_word(draft.text, facts):
        return None
    return ProposedAnswer(question, TextAnswer(text=draft.text), facts, draft.text)


def _says_no_without_proof(answer: ProposedAnswer) -> bool:
    asked = set(plain_words(f"{answer.question.label} {answer.question.description}").split())
    if any(fact.settles & asked for fact in answer.facts):
        return False
    stated = {pair for fact in answer.facts for pair in _pairs(fact.whole_text)}
    denials = {pair for pair in _pairs(answer.words) if _NO.fullmatch(pair[0])}
    return not denials <= stated


def _pairs(text: str) -> Iterator[tuple[str, str]]:
    """Each word with the next, so that a "no" of the facts proves only what it stands before."""
    words = plain_words(text).split()
    return zip_longest(words, words[1:], fillvalue="")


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
    return not adds_a_number_or_name(text, source, allowed=_FIRST_PERSON)
