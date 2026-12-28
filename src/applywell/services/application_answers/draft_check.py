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
from applywell.services.application_answers.settled_questions import Verdict, verdict_on
from applywell.services.application_answers.wording import plain_words
from applywell.services.quoting.word_proof import adds_a_number_or_name

_MOST_CHARACTERS: Final = {"short_text": 200, "long_text": 1500}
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
_SHORT_WORD: Final = 3
_DIGIT: Final = re.compile(r"\d")
# "I would need training" says no without a word for it, and "3-5 years" a length that nobody gave.
# So beside the words of the question and of the facts, a short answer may hold only these.
_ADDS_NOTHING: Final = frozenset(
    (
        *("yes", "i", "im", "ive", "my", "am", "was", "have", "had", "did", "do", "it", "there"),
        *("a", "an", "the", "and", "of", "to", "in", "on", "at", "for", "from", "with", "as"),
        *("by", "since", "until", "where", "which", "that", "this", "these", "also", "currently"),
        *("now", "work", "worked", "working", "used", "experience", "year", "is", "are"),
    )
)
_ASKS_HOW_MANY: Final = re.compile(r"\b(?:how many|years)\b")
_SMALL_NUMBER: Final = re.compile(r"\d{1,2}")
_SAYS_NOT_OF_WHAT: Final = (_ADDS_NOTHING - {"year"}).union(
    ("how", "many", "what", "you", "your", "number", "total", "overall", "professional"),
    ("full", "time", "least", "more", "than", "over", "or", "please", "enter"),
)
_FIRST_PERSON: Final = frozenset(("i", "im", "ive", "id", "ill"))


_SAYS_NOTHING: Final = frozenset(("level", "skill", "what", "your"))
_LEVELS: Final = frozenset(
    (
        *("advanced", "basic", "beginner", "competent", "conversational", "elementary"),
        *("excellent", "expert", "extensive", "fair", "familiar", "fluent", "good", "intermediate"),
        *("knowledgeable", "limited", "little", "moderate", "novice", "poor", "proficient"),
        *("skilled", "solid", "some", "somewhat", "strong", "weak", "well"),
    )
)
_RATINGS: Final = frozenset(
    ("average", "high", "low", "medium", "native", "professional", "very", *_LEVELS)
)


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
    if answer is None or _is_unproven(answer):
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


def _is_unproven(answer: ProposedAnswer) -> bool:
    verdict = _verdict(answer)
    if verdict == "unknown" or (verdict is None and _says_a_no_of_its_own(answer)):
        return True
    says_no = any(_NO.fullmatch(word) for word in plain_words(answer.words).split())
    if verdict in ("yes", "no") and says_no != (verdict == "no"):
        return True
    if _names_a_level_of_its_own(answer):
        return True
    return _is_short(answer.question) and (
        _adds_a_word(answer, is_settled=verdict is not None)
        or (verdict is None and _counts_something_else(answer))
    )


def _verdict(answer: ProposedAnswer) -> Verdict | None:
    settling = (fact.settles for fact in answer.facts if fact.settles)
    verdicts = (verdict_on(answer.question, settles) for settles in settling)
    return next((verdict for verdict in verdicts if verdict), None)


def _is_short(question: Question) -> bool:
    """Where the facts give the words. A longer text has to tell them as a person would."""
    return question.kind != "long_text" or _asks_for_yes_or_no(question)


def _says_a_no_of_its_own(answer: ProposedAnswer) -> bool:
    denials = {pair for pair in _pairs(answer.words) if _NO.fullmatch(pair[0])}
    return not denials <= {pair for fact in answer.facts for pair in _pairs(fact.whole_text)}


def _names_a_level_of_its_own(answer: ProposedAnswer) -> bool:
    """How good someone is has to stand in a fact about the very thing that is asked."""
    asked = _words(answer.question.label) - _ADDS_NOTHING - _LEVELS - _SAYS_NOTHING
    about_it = (words for fact in answer.facts if (words := _words(fact.whole_text)) & asked)
    said = _words(answer.words)
    levels = said if said <= _RATINGS else said & _LEVELS
    return not levels <= frozenset[str]().union(*about_it)


def _adds_a_word(answer: ProposedAnswer, *, is_settled: bool) -> bool:
    """Such as a length, a level or a condition that no fact gives."""
    asked = _words(answer.question.label)
    if not is_settled:
        asked = frozenset(one for one in asked - _RATINGS if not _DIGIT.search(one))
    known = _ADDS_NOTHING.union(asked, *(_words(fact.whole_text) for fact in answer.facts))
    added = _words(answer.words) - known
    return any(not (is_settled and _NO.fullmatch(word)) for word in added)


def _counts_something_else(answer: ProposedAnswer) -> bool:
    """A length or a count has to stand in one fact about the very thing that is asked."""
    asked = plain_words(answer.question.label)
    said = _words(answer.words)
    is_a_small_number = _SMALL_NUMBER.fullmatch(plain_words(answer.words)) is not None
    if not (is_a_small_number or _ASKS_HOW_MANY.search(asked)):
        return False
    wanted = (_words(asked) - _SAYS_NOT_OF_WHAT).union(one for one in said if _DIGIT.search(one))
    return not any(wanted <= _words(fact.whole_text) for fact in answer.facts)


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
