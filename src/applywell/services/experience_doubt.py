"""What is left in doubt: lengths that were not read, and demands made of one level only."""

import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from itertools import islice

from applywell.schemas.experience import MOST_UNREAD
from applywell.services.experience_demand import DEGREE, stands_in_for_a_degree
from applywell.services.experience_figures import Figure
from applywell.services.experience_judging import could_ask_for_years, is_someone_elses
from applywell.services.experience_text import BULLET, PostText, Sentence, quoted
from applywell.services.experience_vocabulary import (
    DEGREE_NAME,
    LEVEL_NAME,
    NUMBER_WORDS,
    OR_ANOTHER,
    PART_WORDS,
    QUALIFICATION,
)

_OR = re.compile(OR_ANOTHER)

_OR_A_FIGURE = re.compile(rf"{OR_ANOTHER}\s+(?:at least\s+)?\d")

NAMES_A_PART = re.compile(
    rf"\b(?:{PART_WORDS}|with)\s+(?:(?:at least|a minimum(?: of)?|minimum(?: of)?|over)\s+)?"
    r"(?:(?:several|many|multiple)\s+)?$"
)

_A_LEVEL = rf"\b{LEVEL_NAME}\b"

_LEVEL = re.compile(
    rf"[\w ]{{0,30}}?{_A_LEVEL}[\w /]{{0,25}}?(?::| - )|"
    rf"for [\w ]{{0,20}}?{_A_LEVEL}[\w /]{{0,15}}?,"
)

_ANOTHER_WAY = re.compile(r"\b(?:equivalent|in lieu|alternatively|substitut\w+)\b")

_SPEAKS_OF_EXPERIENCE = re.compile(r"\b(?:experiences?|exp)\b")

_FOR_A_LEVEL = re.compile(
    r"\d(?:\s*\+)?(?:\s*(?:or more\s+)?(?:years?|yrs?)\b[^.;()\d]{0,30}?)?"
    r"\s*\bfor\s+(?:(?:an?|the|our)\s+)?"
    rf"{LEVEL_NAME}\b"
    r"(?=\.?\s*(?:[).,;:/\n]|$|(?:and|level|role|position|title)\b|-level\b))"
)

_WITHOUT_A_UNIT = re.compile(
    r"(?<![\w.$,-])(?P<count>\d{1,2})\s*\+ (?:(?P<way>(?:with|as|for) (?:an? )?"
    rf"{QUALIFICATION}\b)|"
    r"(?:total|overall)\b(?: \w+){0,2}? experience\b)"
)

_HELD_WITH_YEARS = re.compile(rf"\b{DEGREE_NAME}\s*(?:with|and|\+)\s*$")

_EITHER = re.compile(r"\b(?:or|equivalent)\b")

_A_HISTORY = re.compile(
    r"\b(?:gain|company|business|firm|platform|organi[sz]ation|leader|provider|agency)\b"
    r"[^;]{0,80}?\b(?:with|for|a|an)\b[^;\d]{0,20}$"
)

_A_SIZE = re.compile(
    rf"(?:\d|\b(?:{'|'.join(NUMBER_WORDS[1:])}|thirty|forty|dozen|several|many|numerous|"
    r"multiple|half an?))[\s\d/.+\u00bd-]*$"
)


@dataclass(frozen=True, slots=True)
class Doubt:
    """What is left in doubt, and how it could bear on the figure that decides."""

    minimum: float | None
    may_ask_for_more: bool
    another_way: bool

    def unsettles(self, deciding: float) -> bool:
        if self.may_ask_for_more and (self.minimum is None or self.minimum > deciding):
            return True
        return self.another_way and (self.minimum is None or self.minimum < deciding)


@dataclass(frozen=True, slots=True)
class Unread:
    """A length of time that may be about the person's experience and was not read."""

    sentence: str
    doubt: Doubt


def asked_for_a_level(post: PostText) -> Iterator[str]:
    """Where a post asks more, or less, of one level of the job ("7+ years for Sr.")."""
    for found in islice(_FOR_A_LEVEL.finditer(post.low), MOST_UNREAD):
        yield quoted(post, found.span(), post.sentence_around(*found.span()))


def asked_without_a_unit(post: PostText) -> Iterator[tuple[str, Doubt]]:
    for found in islice(_WITHOUT_A_UNIT.finditer(post.low), MOST_UNREAD):
        another_way = found["way"] is not None
        yield (
            quoted(post, found.span(), post.sentence_around(*found.span())),
            Doubt(float(found["count"]), not another_way, another_way),
        )


def unread_length(
    post: PostText,
    sentence: Sentence,
    span: tuple[int, int],
    figure: Figure | None = None,
    *,
    theirs: bool = False,
) -> Unread:
    asked_here = post.section_at(span[0], sentence) == "required"
    speaks = bool(_SPEAKS_OF_EXPERIENCE.search(post.low, sentence.start, sentence.end))
    sized = (
        (
            post.low.startswith("decade", span[0])
            or bool(_A_SIZE.search(post.low, sentence.start, span[0]))
        )
        and (speaks or asked_here)
        and not NAMES_A_PART.search(post.low, sentence.start, span[0])
        and not _A_HISTORY.search(post.low, sentence.start, span[0])
        and not is_someone_elses(
            post.low[sentence.start : span[0]], post.low[span[1] : sentence.end]
        )
    )
    doubt = doubt_of(post, sentence, figure, sized=sized)
    if theirs:
        doubt = replace(doubt, may_ask_for_more=False)
    return Unread(quoted(post, span, sentence), doubt)


def doubt_of(
    post: PostText,
    sentence: Sentence,
    figure: Figure | None,
    *,
    way: bool = False,
    sized: bool = False,
) -> Doubt:
    low = post.low
    around = (sentence.start, sentence.end)
    bullet = BULLET.match(low, *around)
    start = bullet.end() if bullet else sentence.start
    degree_first = bool(DEGREE.match(low, start, sentence.end))
    if figure is None:
        another_way = level_of(low, sentence) or (degree_first and not _EITHER.search(low, *around))
        return Doubt(None, may_ask_for_more=sized, another_way=another_way)
    if stands_in_for_a_degree(low, sentence, figure.start, figure.end):
        return Doubt(figure.minimum, may_ask_for_more=False, another_way=False)
    speaks = bool(_SPEAKS_OF_EXPERIENCE.search(low, *around))
    offered = (
        degree_first
        or bool(_ANOTHER_WAY.search(low, *around))
        or bool(DEGREE.search(low, *around) and _OR.search(low, *around))
        or bool(_OR_A_FIGURE.search(low, *around))
    )
    return Doubt(
        figure.minimum,
        may_ask_for_more=could_ask_for_years(
            low,
            sentence,
            figure,
            of_them=post.section_at(figure.start, sentence) == "required",
        ),
        another_way=way
        or level_of(low, sentence)
        or (speaks and offered)
        or bool(_HELD_WITH_YEARS.search(low, sentence.start, figure.start)),
    )


def level_of(low: str, sentence: Sentence) -> bool:
    bullet = BULLET.match(low, sentence.start, sentence.end)
    start = bullet.end() if bullet else sentence.start
    return _LEVEL.match(low, start, sentence.end) is not None
