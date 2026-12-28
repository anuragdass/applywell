"""Whether the facts that an answer cites prove it.

What counts is not that the answer sounds like the facts. A yes, a count or a length has to rest on
one fact that names all the question asks about, and any other word has to stand in the facts.
"""

import calendar
import re
import tomllib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from importlib.resources import files
from itertools import zip_longest
from typing import Final

from applywell.schemas.answer_words import AnswerWords
from applywell.schemas.application_answers import AnswerValue
from applywell.schemas.application_forms import Question
from applywell.services.application_answers.form_text import CHOOSING
from applywell.services.application_answers.known_facts import KnownFact
from applywell.services.application_answers.settled_questions import (
    Verdict,
    names_the_fact,
    verdict_on,
)
from applywell.services.application_answers.wording import plain_words
from applywell.services.quoting.denials import turns_a_denial_round
from applywell.services.quoting.new_claims import adds_a_claim
from applywell.services.quoting.word_proof import adds_a_number_or_name
from applywell.services.quoting.wording import stem

_NO: Final = re.compile(
    r"0|zero|no|non|none|nope|n|na|nil|not|nothing|nobody|never|neither|nor|without|yet|false"
    r"|(?:ai|are|ca|could|did|do|does|had|has|have|is|was|were|wo|would)nt|cannot|less|fewer"
    r"|lack|lacks|lacking|unable|unfamiliar|need|needs|learn|beginner|novice|barely|hardly"
    r"|rarely|seldom|unsure"
)
_OPENING: Final = re.compile(
    r"\b(?:what|which|where|when|who|whom|whose|why|how|describe|tell|list|explain"
    r"|(?P<yes_or_no>(?:do|did|have|are|were|can|could|will|would|is|has) (?:you|your|there)))\b"
)
_WORDS: Final = AnswerWords.model_validate(
    tomllib.loads(files(__package__).joinpath("answer_words.toml").read_text(encoding="utf-8"))
)
_ONLY_ASKS: Final = frozenset(map(stem, _WORDS.adds_nothing | _WORDS.only_asks))
_SHORT_WORD: Final = 3
_DIGIT: Final = re.compile(r"\d")
_HOW_LONG: Final = re.compile(r"\bhow long\b|\byears of\b|\bhow much .*experience\b|\bexperience\b")
_FOR_A_NUMBER: Final = re.compile(rf"{_HOW_LONG.pattern}|\bhow many\b|\bwhen\b")
_HOW_MANY: Final = re.compile(r"\bhow many (?P<counted>\w+)")
_MONTHS: Final = frozenset(month.casefold() for month in calendar.month_name if month)
_NEAR: Final = 3
_FIRST_PERSON: Final = frozenset(("i", "im", "ive", "id", "ill"))


@dataclass(frozen=True, slots=True)
class ProposedAnswer:
    question: Question
    value: AnswerValue
    facts: tuple[KnownFact, ...]
    words: str
    """The answer as a person would read it."""


def is_unproven(answer: ProposedAnswer) -> bool:
    settled = [fact.settles for fact in answer.facts if fact.settles]
    if any(names_the_fact(answer.question, one, answer.words) for one in settled):
        return False
    verdict = next(filter(None, (verdict_on(answer.question, one) for one in settled)), None)
    if verdict:
        return not _says_just(verdict, answer)
    if _is_against_the_facts(answer):
        return True
    if answer.question.kind == "long_text" and not _asks_for_yes_or_no(answer.question):
        return _tells_more(answer)
    return _adds_a_word(answer) or (_needs_the_very_thing(answer) and not _is_covered(answer))


def _is_against_the_facts(answer: ProposedAnswer) -> bool:
    return (
        _says_a_no_of_its_own(answer)
        or _names_a_level_of_its_own(answer)
        or _adds_a_name_or_number(answer)
        or turns_a_denial_round(answer.words, _source(answer.facts))
    )


def _says_just(verdict: Verdict, answer: ProposedAnswer) -> bool:
    says_no = any(_NO.fullmatch(word) for word in plain_words(answer.words).split())
    if verdict == "unknown" or says_no != (verdict == "no"):
        return False
    return not _adds_a_word(answer, but=_words(answer.question.label))


def _tells_more(answer: ProposedAnswer) -> bool:
    """A longer text is told as a person would, but still in the words of the facts."""
    if adds_a_claim(
        answer.words, _source(answer.facts), allowed=_FIRST_PERSON | _WORDS.adds_nothing
    ):
        return True
    asks_for_a_number = _FOR_A_NUMBER.search(plain_words(answer.question.label)) is not None
    return asks_for_a_number and bool(_numbers(answer.words)) and not _is_covered(answer)


def _says_a_no_of_its_own(answer: ProposedAnswer) -> bool:
    denials = {pair for pair in _pairs(answer.words) if _NO.fullmatch(pair[0])}
    return not denials <= {pair for fact in answer.facts for pair in _pairs(fact.whole_text)}


def _names_a_level_of_its_own(answer: ProposedAnswer) -> bool:
    """How good someone is has to stand in a fact about the very thing that is asked."""
    asked = _words(answer.question.label) - _WORDS.adds_nothing - _WORDS.only_asks
    about_it = (words for fact in answer.facts if (words := _words(fact.whole_text)) & asked)
    said = _words(answer.words)
    levels = said if said <= _WORDS.levels | _WORDS.levels_alone else said & _WORDS.levels
    return not levels <= frozenset[str]().union(*about_it)


def _adds_a_word(answer: ProposedAnswer, *, but: frozenset[str] = frozenset()) -> bool:
    """Such as a length, a level or a condition that no fact gives."""
    known = _WORDS.adds_nothing.union(but, *(_words(fact.whole_text) for fact in answer.facts))
    return any(not (but and _NO.fullmatch(word)) for word in _words(answer.words) - known)


def _needs_the_very_thing(answer: ProposedAnswer) -> bool:
    """A yes, a count, a length or a date says nothing of what it is about."""
    said = _words(answer.words)
    return (
        _asks_for_yes_or_no(answer.question)
        or "yes" in said
        or bool(_numbers(answer.words) or said & _MONTHS)
    )


def _is_covered(answer: ProposedAnswer) -> bool:
    """Whether one fact holds all that is asked about, and gives the number for that."""
    asked = plain_words(answer.question.label)
    wanted = frozenset(map(stem, asked.split())) - _ONLY_ASKS
    numbers = _numbers(answer.words)
    if not (wanted or numbers):
        return False
    counted = _counted(asked)
    return any(
        wanted <= frozenset(map(stem, words))
        and not any(_NO.fullmatch(word) for word in words)
        and all(_gives(words, number, counted) for number in numbers)
        for words in (plain_words(fact.whole_text).split() for fact in answer.facts)
    )


def _numbers(text: str) -> frozenset[str]:
    return frozenset(word for word in plain_words(text).split() if _DIGIT.search(word))


def _counted(asked: str) -> str | None:
    if found := _HOW_MANY.search(asked):
        return stem(found["counted"])
    return stem("years") if _HOW_LONG.search(asked) else None


def _gives(words: Sequence[str], number: str, counted: str | None) -> bool:
    """Whether the number stands there, right before what is counted: "12 of our people"."""
    behind = (words[place + 1 :][:_NEAR] for place, word in enumerate(words) if word == number)
    return any(counted is None or counted in map(stem, near) for near in behind)


def _asks_for_yes_or_no(question: Question) -> bool:
    opening = _OPENING.search(plain_words(question.label))
    return opening is not None and opening["yes_or_no"] is not None


def _words(text: str) -> frozenset[str]:
    """In the singular, as far as a last letter tells."""
    return frozenset(
        word.removesuffix("s") if len(word) > _SHORT_WORD else word
        for word in plain_words(text).split()
    )


def _pairs(text: str) -> Iterator[tuple[str, str]]:
    """Each word with the next, so that a "no" of the facts proves only what it stands before."""
    words = plain_words(text).split()
    return zip_longest(words, words[1:], fillvalue="")


def _adds_a_name_or_number(answer: ProposedAnswer) -> bool:
    """A choice is worded by the employer, so its capitals and numbers say nothing here."""
    if answer.question.kind in CHOOSING:
        return False
    return adds_a_number_or_name(answer.words, _source(answer.facts), allowed=_FIRST_PERSON)


def _source(facts: Sequence[KnownFact]) -> str:
    return "\n".join(fact.whole_text for fact in facts)
