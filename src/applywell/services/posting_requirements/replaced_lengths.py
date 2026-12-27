"""Where a number of years is one way of several to satisfy a posting."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from applywell.services.posting_requirements.wording import folded
from applywell.services.posting_requirements.years import figures

_QUALIFICATION = re.compile(
    r"\b(?:degree|diploma|bachelor(?:'?s)?|master'?s|doctorate|ph\.?d|mba|ged|graduat\w+|"
    r"certificat\w+|licen[cs]e\w*|b\.?tech|m\.?tech|b\.?sc?|m\.?sc?)\b"
)
_TURN = re.compile(r"\bor\b|\s/\s|\balternatively\b|\b(?:in lieu|instead) of\b")
_BEFORE_A_LENGTH = (
    r"(?:\W|\b(?:an?|the|at|least|minimum|total|equivalent|to|of|about|around|approximately|"
    r"more|than|over|else|in|lieu|failing|that|alternatively)\b)*"
)
_LEADS_TO_A_LENGTH = re.compile(_BEFORE_A_LENGTH)
_LEADS_TO_A_QUALIFICATION = re.compile(
    r",?\s*(?:(?:alternatively|failing that),?\s*)?"
    r"(?:(?!(?:and|with|plus|including)\b)[\w'-]+\s+){0,4}"
)
_ADDS_A_LENGTH = re.compile(rf"(?:\W|\b(?:and|plus|with)\b)*{_BEFORE_A_LENGTH}")
_HAS_ITS_OWN = re.compile(rf"(?:\s+[\w'-]+){{0,6}}?\s+with\b{_BEFORE_A_LENGTH}")
_SIDE_ENDS = re.compile(r"[.;,()]|\b(?:and|plus)\b")
_SENTENCE_ENDS = re.compile(r"[.;]\s+\S")
_WITH = re.compile(r"\bwith\b")
_MOST_WORDS_OF_A_SIDE = 12


@dataclass(frozen=True, slots=True)
class _Term:
    start: int
    end: int
    kind: Literal["length", "qualification"]


@dataclass(frozen=True, slots=True)
class _Choice:
    start: int
    turn: int
    end: int

    def is_split_by(self, places: Sequence[tuple[int, int]]) -> bool:
        """Whether something at these places stands on one side only."""
        inside = [start for start, end in places if self.start < end and start < self.end]
        return bool(inside) and len({start < self.turn for start in inside}) == 1


def is_one_way_of_several(line: str, places: Sequence[tuple[int, int]]) -> bool:
    """Whether what stands at these places can be replaced, where years are on either side.

    "A degree with 8 years or a master's with 6" asks 8 years of some applicants only. Names on
    both sides already say the choice themselves.
    """
    return any(choice.is_split_by(places) for choice in _choices(folded(line)))


def _choices(low: str) -> list[_Choice]:
    lengths = [_Term(it.start, it.end, "length") for it in figures(low)]
    if not lengths:
        return []
    terms = sorted(
        (*lengths, *(_Term(*it.span(), "qualification") for it in _QUALIFICATION.finditer(low))),
        key=lambda term: term.start,
    )
    choices = []
    for turn in _TURN.finditer(low):
        if any(it.start < turn.end() and turn.start() < it.end for it in lengths):
            continue
        after = next((term for term in terms if term.start >= turn.end()), None)
        if after is None or not _follows(low, turn.end(), after):
            continue
        before = _side_before(low, [term for term in terms if term.end <= turn.start()], turn)
        if (
            after.kind == "length"
            or any(term.kind == "length" for term in before)
            or _set_apart_with_a_length(low, turn, after, lengths)
        ):
            start = before[0].start if before else turn.start()
            choices.append(_Choice(start, turn.start(), _end_of_side(low, after, lengths)))
    return choices


def _set_apart_with_a_length(
    low: str, turn: re.Match[str], after: _Term, lengths: Sequence[_Term]
) -> bool:
    """ "A degree, or a diploma with 6 years" asks 6 years of one side; without the comma, or with
    more commas as in "a BSc, MSc, or PhD with 6 years", they may be asked of all."""
    if low[: turn.start()].count(",") != 1 or not low[: turn.start()].rstrip().endswith(","):
        return False
    own = next((it for it in lengths if it.start >= after.end), None)
    return own is not None and _HAS_ITS_OWN.fullmatch(low, after.end, own.start) is not None


def _follows(low: str, turn_end: int, after: _Term) -> bool:
    leads = _LEADS_TO_A_LENGTH if after.kind == "length" else _LEADS_TO_A_QUALIFICATION
    return leads.fullmatch(low, turn_end, after.start) is not None


def _side_before(low: str, terms: list[_Term], turn: re.Match[str]) -> list[_Term]:
    """What the choice replaces, in order: "a degree with 8 years", or only the nearest."""
    side: list[_Term] = []
    reached = turn.start()
    for term in reversed(terms):
        between = low[term.end : reached]
        if _SENTENCE_ENDS.search(between) or len(between.split()) > _MOST_WORDS_OF_A_SIDE:
            break
        if side and side[0].kind == "qualification" and term.kind == "length":
            # "5 years, and a bachelor's or 3 patents": only "with" ties the years to the degree.
            if not _WITH.search(between):
                break
        elif side and term.kind == "length":
            break
        side.insert(0, term)
        reached = term.start
    return side


def _end_of_side(low: str, after: _Term, lengths: Sequence[_Term]) -> int:
    end = after.end
    while stop := _SIDE_ENDS.search(low, end):
        added = next((it for it in lengths if it.start >= stop.start()), None)
        if added is None or not _ADDS_A_LENGTH.fullmatch(low, stop.start(), added.start):
            return stop.start()
        end = added.end
    return len(low)
