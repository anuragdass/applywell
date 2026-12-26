"""Which figures are different ways to meet one demand, and which may be without saying so."""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise

from applywell.schemas.experience import ExperienceDemand
from applywell.services.experience_demand import Asking, stands_in_for_a_degree
from applywell.services.experience_figures import Figure
from applywell.services.experience_text import Sentence
from applywell.services.experience_vocabulary import DEGREE_NAME, OR_ANOTHER, PART_WORDS

GAP_BETWEEN_OR = 200

_GAP_BETWEEN_WAYS = 300

_LEFT_IN_A_ROW = 40

_OR = re.compile(OR_ANOTHER)

_SECOND_WAY = re.compile(
    r"(?:\s|,|\b(?:a|an|the|with|at least|minimum|of|over|more than|alternatively)\b)*"
    rf"(?:(?:{DEGREE_NAME}|ms|m\.s|ph\.d|associate|high school|certification)\b.{{0,80}})?",
    re.DOTALL,
)

_OR_AS_MUCH = re.compile(r"\bor (?:(?:the|an?) )?equivalent\b")

_A_PART = re.compile(rf"\b{PART_WORDS}\b")

_EITHER_OF_TWO = re.compile(rf"(?<!and/){OR_ANOTHER}| / ")

_STARTS_ANOTHER = re.compile(r",\s*(?:\d|(?:and|with|including)\b)|;|\. ")

_A_LATER_PART = re.compile(rf"\b(?:{PART_WORDS}|with (?:at least|a minimum|minimum))\b")

_ROW = re.compile(
    r"\s*(?:[-*\u2022]\s*)?(?![^\n]*\b(?:experience|exp|you|we|someone|candidates?|preferred|"
    r"preferably|required|requirements?|must|minimum|bonus|nice)\b)"
    r"[\w .&+'/-]{1,40}?(?::| - |\(|\bwith\b|\+)\s*(?:(?:at least|minimum|min)\s+)?"
)


@dataclass(frozen=True, slots=True)
class Read:
    figure: Figure
    asking: Asking
    subject: str | None
    evidence: str
    sentence: Sentence
    way: bool
    """Stated for one degree or level among several."""
    is_part: bool = False


def with_their_parts(read: Sequence[Read]) -> tuple[Read, ...]:
    """What is demanded of a part ("including at least 5 years") is demanded of its whole."""
    parts = list(read)
    whole = 0
    for position, one in enumerate(parts):
        if not one.is_part or one.sentence.start != parts[whole].sentence.start:
            whole = position
        elif one.asking.requirement == "required" and parts[whole].asking == Asking("unknown"):
            parts[whole] = replace(parts[whole], asking=Asking("required"))
    return tuple(parts)


def alternative_groups(low: str, read: Sequence[Read], *, first: int) -> Iterator[int | None]:
    groups = list(range(first, first + len(read)))
    for position, (one, other) in enumerate(pairwise(read), start=1):
        if _is_another_way(low, one, other):
            groups[position] = groups[position - 1]
    for group in groups:
        yield group if groups.count(group) > 1 else None


def open_choices(
    low: str, read: Sequence[Read], groups: Sequence[int | None]
) -> Iterator[tuple[float, float]]:
    """Pairs of figures that may be a choice and that no proven form has read as one."""
    for (one, group), (other, next_group) in pairwise(zip(read, groups, strict=True)):
        if group is not None and group == next_group:
            continue
        start, end = one.figure.end, other.figure.start
        if _is_no_choice(low, one, other):
            continue
        if _is_joined(low, start, end) or (_is_a_row(low, one) and _is_a_row(low, other)):
            fewer, more = sorted((one.figure.minimum, other.figure.minimum))
            yield fewer, more


def _is_no_choice(low: str, one: Read, other: Read) -> bool:
    """A part of a whole, and years that only stand in for a degree, are no second way."""
    start, end = one.figure.end, other.figure.start
    higher = max(one, other, key=lambda read: read.figure.minimum)
    return bool(
        _A_LATER_PART.search(low, start, end) or _OR_AS_MUCH.search(low, start, end)
    ) or stands_in_for_a_degree(low, higher.sentence, higher.figure.start, higher.figure.end)


def _is_joined(low: str, start: int, end: int) -> bool:
    if not 0 <= end - start <= GAP_BETWEEN_OR or low.find("\n", start, end) >= 0:
        return False
    ways = tuple(_EITHER_OF_TWO.finditer(low, start, end))
    return bool(ways) and _STARTS_ANOTHER.search(low, ways[-1].end(), end) is None


def _is_a_row(low: str, read: Read) -> bool:
    closing = low.find("\n", read.figure.end, read.figure.end + _LEFT_IN_A_ROW)
    if closing < 0 and len(low) > read.figure.end + _LEFT_IN_A_ROW:
        return False
    line = low.rfind("\n", read.sentence.start, read.figure.start) + 1
    return _ROW.fullmatch(low, max(line, read.sentence.start), read.figure.start) is not None


def _is_another_way(low: str, one: Read, other: Read) -> bool:
    start, end = one.figure.end, other.figure.start
    gap = end - start
    if one.way and other.way:
        return 0 <= gap <= _GAP_BETWEEN_WAYS
    if not 0 <= gap <= GAP_BETWEEN_OR or _A_PART.search(low, start, end):
        return False
    same_sentence = one.sentence.start == other.sentence.start
    if (
        same_sentence
        and _OR_AS_MUCH.search(low, start, end)
        and (one.way or low[:end].endswith("("))
    ):
        return True
    ways = tuple(_OR.finditer(low, start, end))
    return bool(ways) and _SECOND_WAY.fullmatch(low, ways[-1].end(), end) is not None


def has_an_easier_way(demands: Sequence[ExperienceDemand], deciding: ExperienceDemand) -> bool:
    """A lower way that is only said to be preferred may or may not be open to everyone."""
    return deciding.alternative_group is not None and any(
        demand.alternative_group == deciding.alternative_group
        and demand.minimum_years < deciding.minimum_years
        for demand in demands
    )
