"""Sentences, and what in one may make a claim weaker. Nothing here makes a claim stronger."""

import re

from applywell.schemas.requirements import Strength
from applywell.services.experience_figures import NUMBER
from applywell.services.experience_text import INSISTS, SAME_LENGTH
from applywell.services.experience_vocabulary import DOUBTED, WISHED
from applywell.services.posting_requirements.sections import Section

_SENTENCE_END = re.compile(
    r"(?<=[.!?;])(?<!e\.g\.)(?<!i\.e\.)(?<!etc\.)(?<!vs\.)(?<!yrs\.)(?<!yr\.)(?<!min\.)"
    r"(?<!exp\.)\s+"
)
_CLAUSE_END = re.compile(r",|\s-\s|[()]|\b(?:but|however|while|although)\b")
_WISH = re.compile(WISHED)
_DOUBT = re.compile(DOUBTED)
_INSISTED = re.compile(
    rf"\b(?:{INSISTS}|need to have|you(?:'ll| will)? need|we need|(?:is|are) needed|"
    r"minimum|at least)\b"
)
# "5 years on sites, ideally in schools": what follows the word is wished for, not what is before.
_LEADS_ON = re.compile(r"(?:ideally|preferably|preferable)\b(?=\W+\w)")
_LEADS_ON_TO_A_PHRASE = re.compile(r"\w+\W+(?:in|with|at|from|on|within)\b")
# What may stand before a wish in a clause that speaks of nothing of its own: ", is a plus".
_NO_SUBJECT = re.compile(
    r"(?:\W|\b(?:is|are|would|will|be|a|an|the|highly|strongly|definitely|also|not|but|though|"
    r"it's|that's|if|as|or)\b)*"
)
_SET_APART = re.compile(r"[,(]|\s-\s")
_THE_APPLICANT = re.compile(
    r"\b(?:you\w*|candidates?|applicants?|we(?:'re| are) (?:looking|seeking)|eligib\w+|"
    r"right to work|visa)\b"
)


# "You will load your own trailer" says what the work is; "you will need" and the like ask.
_WILL_DO = re.compile(
    r"\byou(?:'ll| will) (?!(?:also|need|have|bring|hold|possess|already|come|show|demonstrate|"
    r"know|thrive|succeed|excel)\b)(?!be (?!(?:\w+ing|responsible)\b))"
)
_SHOULD_HAVE = re.compile(r"\bshould (?:have|possess)\b")
# "- 5+ years managing teams" asks, wherever it stands.
_OPENS_WITH_A_LENGTH = re.compile(
    rf"\W*(?:(?:at least|minimum(?: of)?)\s+)?{NUMBER}\+?(?:\s*(?:-|to)\s*{NUMBER}\+?)?"
    r"\s*(?:years?|yrs?)\b"
)


def folded(text: str) -> str:
    """Lower case with plain dashes, apostrophes and spaces, position for position."""
    return text.translate(SAME_LENGTH).lower()


def asks(line: str) -> bool:
    """Whether its words plainly ask or wish for something."""
    low = folded(line)
    return bool(_INSISTED.search(low) or _WISH.search(low))


def speaks_of_the_applicant(low: str) -> bool:
    return _THE_APPLICANT.search(low) is not None


def sentences_of(line: str) -> list[tuple[int, int]]:
    ends = [(found.start(), found.end()) for found in _SENTENCE_END.finditer(line)]
    starts = [0, *(end for _, end in ends)]
    return list(zip(starts, [*(start for start, _ in ends), len(line)], strict=True))


def _clause_at(sentence: str, start: int, end: int) -> tuple[int, int]:
    first = 0
    for found in _CLAUSE_END.finditer(sentence):
        if found.end() <= start:
            first = found.end()
        elif found.start() >= end:
            return first, found.start()
    return first, len(sentence)


def _only_a_duty(low: str, section: Section) -> bool:
    if _INSISTED.search(low) or _SHOULD_HAVE.search(low) or _OPENS_WITH_A_LENGTH.match(low):
        return False
    return section == "used" or (_WILL_DO.search(low) is not None and "if you" not in low)


def weakened(strength: Strength, sentence: str, start: int, end: int, section: Section) -> Strength:
    """A "must" stands only where nothing near the name at these positions speaks against it.

    A word of its own clause always counts; one elsewhere in the sentence counts unless that
    clause itself insists.
    """
    if strength != "must":
        return strength
    low = folded(sentence)
    first, last = _clause_at(low, start, end)
    insisted = bool(_INSISTED.search(low, first, last))

    def applies(word: re.Match[str], *, of_its_own: bool) -> bool:
        leads_on = (
            word.start() >= end
            and _LEADS_ON.match(low, word.start()) is not None
            and (
                _LEADS_ON_TO_A_PHRASE.match(low, word.start()) is not None
                or _SET_APART.search(low, end, word.start()) is not None
            )
        )
        if leads_on:
            return False
        if first <= word.start() < last:
            return True
        if insisted or not of_its_own or word.start() < end:
            return not insisted
        # "Java, RoCE is a plus" wishes for RoCE.
        clause, _ = _clause_at(low, word.start(), word.end())
        return _NO_SUBJECT.fullmatch(low, clause, word.start()) is not None

    if any(applies(word, of_its_own=True) for word in _WISH.finditer(low)) or (
        section == "nice" and not insisted
    ):
        return "nice"
    if any(applies(word, of_its_own=False) for word in _DOUBT.finditer(low)):
        return "unclear"
    if _only_a_duty(low, section):
        return "used"
    about_others = section == "not_asked" and not speaks_of_the_applicant(low)
    return "unclear" if about_others else "must"
