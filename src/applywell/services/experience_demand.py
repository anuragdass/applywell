"""What a demand says: how firmly it is asked of the person, and what the years are of."""

import re
from dataclasses import dataclass

from applywell.schemas.experience import SUBJECT_LENGTH, Requirement
from applywell.services.experience_figures import Figure
from applywell.services.experience_text import INSISTED, INSISTS, PostText, Sentence
from applywell.services.experience_vocabulary import (
    DEGREE_NAME,
    NUMBER_WORDS,
    PART_WORDS,
    WISH_WORDS,
)

_PART_BREAK = re.compile(r"[,;()]|(?<!experience)(?<!exp) - |\bbut\b")

ASKED = re.compile(
    rf"\b(?:{INSISTS}|minimum|min|at least|no less than|not less than|you have|you've|"
    r"you(?:'ll| will)? (?:need|bring)|needs?|needed|should|looking for|seek(?:s|ing)?|hiring|"
    r"recruiting|(?:we|they) (?:want|expect|ask)|expected|we(?:'re| are) after|candidates?|"
    r"applicants?|someone|person|ideal|eligibility|requirements?:|"
    r"(?:experience|exp)(?: range| level)?\.?\s*(?::| - ))"
)

_WISH = (
    rf"(?:{WISH_WORDS}|an? (?:(?:big|strong|definite|huge) )?(?:plus|bonus|advantage|asset)|"
    r"nice[ -]to[ -]have|good[ -]to[ -]have)"
)

_WISHED = re.compile(
    rf"\b(?:{WISH_WORDS}|a plus|a (?:big|strong|definite|huge) plus|bonus|"
    r"nice[ -]to[ -]have|good[ -]to[ -]have|advantage|"
    r"(?:an?|considered(?: an?)?) (?:\w+ )?asset|"
    r"(?:is|are|be|considered) (?:\w+ )?(?:recommended|helpful|useful|lovely)|"
    r"(?:recommended|helpful|useful|lovely|asset)(?=\s*(?:$|[.;,)!\n]))|"
    r"would be (?:great|nice|welcome)|(?:typical|average|most) (?:candidates?|hires|applicants)|"
    r"not (?:required|essential|mandatory|necessary|needed)|(?:great|nice|ideal|brilliant) if)\b|"
    r"\(ideal(?:ly)?\)"
)

_WISH_BEFORE = re.compile(
    rf"\s*(?:[-*\u2022]\s*)?(?:(?:{_WISH}(?: points)?|bonus(?: points)?(?=\s*[:-]))\s*[:,-]?\s*"
    r"(?:(?:if )?you(?:'ll)? (?:have|bring) )?|"
    r"(?:it (?:is|would be) )?(?:lovely|great|nice) if you (?:have|had|bring) |"
    r"(?:typical|average|most) (?:candidates?|hires|applicants) (?:have|bring) )"
    r"(?:(?:around|some|about|with)\s+)?"
)

_DOUBTFUL_LABEL = re.compile(r"\s*(?:[-*\u2022]\s*)?(?:desired|desirable)\b[^.;:\d-]{0,30}[:-]")

_AS_EXPERIENCE = r"(?:\s+(?:of\s+)?(?:[a-z][a-z-]*\s+){0,3}?(?:experience|exp)\b)"

_SAME_SUBJECT = r"\s+(?!(?:with|and|or|but|required|must)\b)[a-z][\w'-]*"

_WISH_AFTER = re.compile(
    r"\+?(?:\s*(?:years?|yrs?)\b'?)?(?:"
    rf"{_AS_EXPERIENCE}?\s*(?:[,:-]\s*)?\(?"
    rf"(?:(?:strongly|highly)\s+)?{_WISH}|"
    rf"(?:(?:{_AS_EXPERIENCE}|\s+(?:(?:in|with|as|at)\b|[a-z]+ing\b))"
    rf"(?:{_SAME_SUBJECT}){{0,8}}?)?\s+"
    r"(?:is|are|would be|will be|considered)\s+(?:(?:considered|strongly|highly)\s+)?"
    rf"(?:{_WISH}|great|nice|welcome))"
    r"\)?(?:,? (?:but )?not (?:required|essential|mandatory|necessary))?\s*(?:[.!;]|$)"
)

_TAGGED = re.compile(r"[^.;,()]*\((required|preferred|ideal(?:ly)?|desirable)\)(?!\s*,)")

_WISH_ALONE = re.compile(rf"\s*(?:(?:strongly|highly|is|are|would be|also)\s+)*{_WISH}\s*[.!]*\s*")

_DENIED = re.compile(
    r"(?<![\w-])(?:no(?!t? (?:less|fewer) than)|not(?! (?:less than|fewer than|only))|never|"
    r"avoid\w*)(?![\w-])|n't\b"
)

_LIMITED = re.compile(
    rf"\b(?:(?:up ?to|under|below|within)(?=\s+(?:\d|{'|'.join(NUMBER_WORDS[1:11])}))|"
    r"(?:no|not) more than|(?<!no )(?<!not )(?:less|fewer) than|at most|"
    r"max(?:imum)?|or (?:less|fewer))"
    r"\b|\(\s*\d+\s*(?:min|minimum)\b"
)

_AN_AGE_AFTER = re.compile(r"[\s-]*(?:age\b|year[ -](?:group|range)s?\b)")

_WELCOMED_INSTEAD = re.compile(r"\b(?:freshers?|graduates?|grads?)\b[^.;\d]{0,30}\bor\s*$")

_STANDS_IN = re.compile(r"\b(?:in lieu|instead|substitut\w+)\b")

_WILL_BE_GIVEN = re.compile(r"(?:\byou(?:'ll| will)? |^\W*)(?:gain|earn|get|receive)\b")

_DEGREE = rf"(?:{DEGREE_NAME}|graduate of)"

DEGREE = re.compile(rf"\b{_DEGREE}\b")

_OR_NOT_EQUAL = r"\bor\b(?!\s+(?:equivalent|higher|above|more|related|similar))"

_SAME_WAY = r"(?:(?!\b(?:and|with|plus)\b)[^.;,\d])"

_A_DEGREE_INSTEAD_BEFORE = re.compile(
    rf"\b{_DEGREE}\b[^.;\d]{{0,90}}?{_OR_NOT_EQUAL}{_SAME_WAY}{{0,40}}$"
)

_A_DEGREE_INSTEAD_AFTER = re.compile(
    rf"{_SAME_WAY}{{0,60}}?,?\s*{_OR_NOT_EQUAL}{_SAME_WAY}{{0,30}}?\b{_DEGREE}\b"
    r"(?![^.;\d]{0,40}\d)"
)

_YEARS_ALREADY = re.compile(r"\b(?:years?|yrs?|months?)\b")

_ADDS_TO_WHAT_CAME_BEFORE = re.compile(rf"\s*{PART_WORDS}\b")

_NARROWS_WHAT_FOLLOWS = re.compile(r"\s*(?:(?:in|with|within|from|at|on|a|an)\b|[a-z]+ing\b)")

_LEADING_FILLER = re.compile(
    r"(?:[\s,'/&+-]*\b(?:of|a|an|the|relevant|professional|work|working|total|overall|"
    r"hands[ -]on|prior|previous|proven|solid|demonstrated|related|similar|full[ -]time|paid|"
    r"industry|post[ -]qualification|progressive|practical|minimum|strong|direct|combined|"
    r"or more|and above|plus|required|preferred)(?![\w-]))*"
)

_SUBJECT_AFTER = re.compile(r"\s*(?:(?:in|with|as|of)\b|(?!including\b)(?=[a-z]{3,}ing\b))")

_SUBJECT_END = re.compile(
    r"[,.;:()|!?\n\u2022]| - |\b(?:is|are|required|requires|preferred|preferably|would|will|"
    r"and a|and an|or a|or an|plus|including)\b|\d+\+?\s*(?:years?|yrs?)\b"
)


@dataclass(frozen=True, slots=True)
class Asking:
    requirement: Requirement
    hedged: bool = False
    """The sentence denies, limits or replaces the figure, so it can never decide."""


_DOUBTED = Asking("unknown", hedged=True)


def asking_of(
    post: PostText, sentence: Sentence, start: int, end: int, *, in_title: bool
) -> Asking:
    low = post.low
    section = post.section_at(start, sentence)
    first, last = sentence.start, sentence.end
    for found in _PART_BREAK.finditer(low, sentence.start, start):
        first = found.end()
    if closing := _PART_BREAK.search(low, end, sentence.end):
        last = closing.start()
    if _ADDS_TO_WHAT_CAME_BEFORE.match(low, first, last):
        first = sentence.start
    own = low[first:last]
    wished = _wished(low, sentence, (start, end), (first, last))
    tag = _TAGGED.match(low, end, sentence.end)
    if tag and tag[1] == "required":
        return Asking("required")
    if tag or wished:
        return _DOUBTED if INSISTED.search(own) else Asking("preferred")
    if wished is False or section == "doubtful" or _is_hedged(low, sentence, own, start, end):
        return _DOUBTED
    if section == "preferred":
        return _DOUBTED if INSISTED.search(own) else Asking("preferred")
    return Asking(section or ("required" if in_title or ASKED.search(own) else "unknown"))


def _wished(
    low: str, sentence: Sentence, years: tuple[int, int], clause: tuple[int, int]
) -> bool | None:
    """Whether the years are wished for (True), something near them is (False), or neither."""
    start, end = years
    if _DOUBTFUL_LABEL.match(low, sentence.start, start):
        return False
    if (
        _WISH_BEFORE.fullmatch(low, sentence.start, start)
        or _WISH_BEFORE.fullmatch(low, clause[0], start)
        or _WISH_AFTER.match(low, end, sentence.end)
    ):
        return True
    for wish in _WISHED.finditer(low, *clause):
        narrows = (
            wish.start() >= end
            and wish[0] in ("ideally", "preferably")
            and _NARROWS_WHAT_FOLLOWS.match(low, wish.end(), clause[1])
        )
        if not narrows:
            return False
    later = _PART_BREAK.split(low[clause[1] : sentence.end])
    return False if any(map(_WISH_ALONE.fullmatch, later)) else None


def stands_in_for_a_degree(low: str, sentence: Sentence, start: int, end: int) -> bool:
    """Whether the years are only the way around a degree that is otherwise asked for."""
    degree_instead = _A_DEGREE_INSTEAD_BEFORE.search(
        low, sentence.start, start
    ) and not _YEARS_ALREADY.search(low, sentence.start, start)
    return bool(
        _STANDS_IN.search(low, sentence.start, sentence.end)
        or degree_instead
        or _A_DEGREE_INSTEAD_AFTER.match(low, end, sentence.end)
    )


def _is_hedged(low: str, sentence: Sentence, own: str, start: int, end: int) -> bool:
    whole = (sentence.start, sentence.end)
    return bool(
        _DENIED.search(low, *whole)
        or _LIMITED.search(low, *whole)
        or _WILL_BE_GIVEN.search(own)
        or _AN_AGE_AFTER.match(low, end, sentence.end)
        or _WELCOMED_INSTEAD.search(low, sentence.start, start)
        or stands_in_for_a_degree(low, sentence, start, end)
    )


def subject_of(
    post: PostText, figure: Figure, linked: re.Match[str] | None, sentence: Sentence
) -> str | None:
    if linked and (named := _named(post, *linked.span("between"))):
        return named
    start = linked.end() if linked else figure.end
    opening = _SUBJECT_AFTER.match(post.low, start, sentence.end)
    if opening is None:
        return None
    start = opening.end()
    limit = min(sentence.end, start + SUBJECT_LENGTH)
    closing = _SUBJECT_END.search(post.low, start, limit)
    if closing is None and limit < sentence.end:
        limit = max(post.low.rfind(" ", start, limit), start)
    return _named(post, start, closing.start() if closing else limit)


def _named(post: PostText, start: int, end: int) -> str | None:
    filler = _LEADING_FILLER.match(post.low, start, end)
    start = filler.end() if filler else start
    named = " ".join(post.written[start:end].split()).strip(" -,'/&+")
    if DEGREE.match(named.lower()) or not any(map(str.isalpha, named)):
        return None
    return named[:SUBJECT_LENGTH].rstrip()
