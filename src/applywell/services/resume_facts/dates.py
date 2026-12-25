"""Reads the dates that the resume text writes. A model only says which words to read."""

import re
from bisect import bisect_right, insort
from collections.abc import Hashable
from dataclasses import dataclass
from enum import Enum

from applywell.schemas.resume_facts import DropReason, PartialDate
from applywell.services.resume_facts.text_index import fold

_MONTHS = 12
_MOST_DAYS = 31
_MONTH_NUMBERS = {
    name: number
    for number, names in enumerate(
        (
            "jan january",
            "feb february",
            "mar march",
            "apr april",
            "may",
            "jun june",
            "jul july",
            "aug august",
            "sep sept september",
            "oct october",
            "nov november",
            "dec december",
        ),
        start=1,
    )
    for name in names.split()
}
_MONTH = rf"\b(?P<month>{'|'.join(sorted(_MONTH_NUMBERS, key=len, reverse=True))})\b\.?"
# Years that a working life can hold; any other number is not a date.
_YEAR = r"(?P<year>(?:19[5-9]|20\d)\d)(?!\d)"
_SEPARATOR = r"\s*(?:-|\bto\b|\buntil\b|\btill\b|\bthrough\b)\s*"
_DAY_MONTH_YEAR = re.compile(rf"\b(?P<first>\d\d?)([/.-])(?P<second>\d\d?)\2{_YEAR}")
_DAY = r"\d\d?(?:st|nd|rd|th)?\b"
_NAMED_MONTH = re.compile(rf"(?:\b{_DAY}\s+)?{_MONTH}[\s,/-]*(?:{_DAY}[\s,]*)?{_YEAR}")
# "Jun - Aug 2022": the year is written once for both months.
_SHARED_YEAR = re.compile(rf"{_MONTH}(?={_SEPARATOR}[a-z]+\.?\s*{_YEAR})")
_MONTH_YEAR = re.compile(rf"\b(?P<month>0?[1-9]|1[0-2])(?:[/.-]|\s/\s){_YEAR}")
_YEAR_MONTH = re.compile(rf"\b{_YEAR}[/.-](?P<month>0[1-9]|1[0-2])\b")
_BARE_YEAR = re.compile(rf"\b{_YEAR}")
# "Jun'18"
_SHORT_YEAR = re.compile(rf"{_MONTH}\s*'\s*(?P<short>\d\d)(?!\d)")
# "2020/21" is an academic year, which proves neither.
_ACADEMIC_YEAR = re.compile(rf"\b{_YEAR}/\d\d(?![\d/.-])")
_PRESENT = re.compile(
    rf"(?:{_SEPARATOR}(?:(?:till|to)\s+)?(?:present|current(?:ly)?|now|ongoing|date|today)\b"
    r"|\s*-?\s*onwards?\b)"
)
_JOINED_AFTER = re.compile(_SEPARATOR)
_UNREADABLE_AFTER = re.compile(rf"{_SEPARATOR}(?=['\d]|{_MONTH})")
_UNREADABLE_BEFORE = re.compile(rf"(?:'?\d+|{_MONTH}){_SEPARATOR}$")
_SINCE_BEFORE = re.compile(r"\bsince\s*$")
_START_BEFORE = re.compile(r"\b(?:since|from|joined(?: in)?|started(?: in)?)\s*$")
_LAST_SHORT_YEAR_OF_THIS_CENTURY = 49
# Words that bear on a date stand right beside it; reading further back costs time on long lines.
_BEFORE = 40
_WORDS_AROUND_DATES = re.compile(
    r"\b(?:present|current(?:ly)?|now|ongoing|date|today|till|to|until|through|since|from"
    r"|expected|graduated|onwards?|joined|started|in)\b"
)


class _Open(Enum):
    PRESENT = "present"
    UNREADABLE = "unreadable"


@dataclass(frozen=True)
class _Mention:
    year: int | None
    month: int | None
    start: int
    end: int

    @property
    def date(self) -> PartialDate | None:
        return None if self.year is None else PartialDate(year=self.year, month=self.month)

    def overlaps(self, region: tuple[int, int]) -> bool:
        return self.start < region[1] and region[0] < self.end


type _End = _Mention | _Open


@dataclass(frozen=True)
class ReadDates:
    start: PartialDate | None = None
    end: PartialDate | None = None
    current: bool = False
    refusal: DropReason | None = None

    @property
    def found(self) -> bool:
        return self.current or self.start is not None or self.end is not None


def read_dates(
    context: str, pointed_at: tuple[int, int] | None, *, lone_date_is_an_end: bool
) -> ReadDates:
    """The period written in `context` where `pointed_at` is, or anywhere if it is None.

    A lone date without a word such as "since" is a graduation in education, unclear in work.
    """
    text = fold(context)
    region = (
        (0, len(text))
        if pointed_at is None
        else (len(fold(context[: pointed_at[0]])), len(fold(context[: pointed_at[1]])))
    )
    mentions = _mentions(text)
    match [
        ends
        for ends in _ranges(text, mentions)
        if any(isinstance(end, _Mention) and end.overlaps(region) for end in ends)
    ]:
        case []:
            touched = [mention for mention in mentions if mention.overlaps(region)]
            return _read_lone_dates(text, touched, lone_date_is_an_end=lone_date_is_an_end)
        case [(first, last)]:
            return _read_range(first, last)
        case _:
            return ReadDates(refusal=DropReason.AMBIGUOUS_DATES)


@dataclass(frozen=True)
class Periods:
    """Each period and each date on its own that a line writes, however often."""

    ranges: frozenset[tuple[Hashable, Hashable]] = frozenset()
    lone: frozenset[Hashable] = frozenset()


def written_periods(line: str) -> Periods:
    text = fold(line)
    mentions = _mentions(text)
    ranges = frozenset(
        (_identity(first), _identity(last)) for first, last in _ranges(text, mentions)
    )
    ends = {end for period in ranges for end in period}
    return Periods(ranges, frozenset(mention.date for mention in mentions) - ends)


def writes_a_date(value: str) -> bool:
    return bool(_mentions(fold(value)))


def is_only_dates(line: str) -> bool:
    text = fold(line)
    mentions = _mentions(text)
    edges = [0, *(edge for mention in mentions for edge in (mention.start, mention.end)), len(text)]
    between = " ".join(text[start:end] for start, end in zip(edges[::2], edges[1::2], strict=True))
    return bool(mentions) and not any(map(str.isalnum, _WORDS_AROUND_DATES.sub(" ", between)))


def _read_range(first: _End, last: _End) -> ReadDates:
    start = first.date if isinstance(first, _Mention) else None
    end = last.date if isinstance(last, _Mention) else None
    current = last is _Open.PRESENT
    if start and end and _is_later(start, end):
        return ReadDates(refusal=DropReason.DATES_OUT_OF_ORDER)
    complete = start is not None and (current or end is not None)
    return ReadDates(start, end, current, None if complete else DropReason.DATE_NOT_FOUND)


def _read_lone_dates(
    text: str, mentions: list[_Mention], *, lone_date_is_an_end: bool
) -> ReadDates:
    dates = {mention.date for mention in mentions}
    if not dates or dates == {None}:
        return ReadDates()
    for mention in mentions:
        window = max(0, mention.start - _BEFORE)
        if _START_BEFORE.search(text, window, mention.start):
            since = _SINCE_BEFORE.search(text, window, mention.start)
            return ReadDates(start=mention.date, current=since is not None)
    if lone_date_is_an_end and len(dates) == 1:
        return ReadDates(end=mentions[0].date)
    return ReadDates(refusal=DropReason.AMBIGUOUS_DATES)


def _is_later(start: PartialDate, end: PartialDate) -> bool:
    if start.year != end.year:
        return start.year > end.year
    return start.month is not None and end.month is not None and start.month > end.month


def _mentions(text: str) -> list[_Mention]:
    found: list[_Mention] = []

    def add(match: re.Match[str], month: int | None, year: int | None) -> None:
        start, end = match.span()
        # Kept in order and apart, so only the two neighbours can overlap.
        place = bisect_right(found, start, key=_start)
        clear_before = place == 0 or found[place - 1].end <= start
        clear_after = place == len(found) or found[place].start >= end
        if clear_before and clear_after:
            insort(found, _Mention(year, month, start, end), key=_start)

    for match in _DAY_MONTH_YEAR.finditer(text):
        add(match, _month_of(int(match["first"]), int(match["second"])), int(match["year"]))
    for pattern in (_NAMED_MONTH, _SHARED_YEAR):
        for match in pattern.finditer(text):
            add(match, _MONTH_NUMBERS[match["month"]], int(match["year"]))
    for match in _SHORT_YEAR.finditer(text):
        short = int(match["short"])
        century = 2000 if short <= _LAST_SHORT_YEAR_OF_THIS_CENTURY else 1900
        add(match, _MONTH_NUMBERS[match["month"]], century + short)
    for match in _MONTH_YEAR.finditer(text):
        add(match, int(match["month"]), int(match["year"]))
    for match in _YEAR_MONTH.finditer(text):
        # "2011-12" may be an academic year, so it proves neither a month nor a year.
        if int(match["month"]) != (int(match["year"]) + 1) % 100:
            add(match, int(match["month"]), int(match["year"]))
        else:
            add(match, None, None)
    for match in _ACADEMIC_YEAR.finditer(text):
        add(match, None, None)
    for match in _BARE_YEAR.finditer(text):
        add(match, None, int(match["year"]))
    return found


def _start(mention: _Mention) -> int:
    return mention.start


def _month_of(first: int, second: int) -> int | None:
    """Indian and US dates order day and month differently."""
    months = {
        month
        for day, month in ((first, second), (second, first))
        if 1 <= day <= _MOST_DAYS and 1 <= month <= _MONTHS
    }
    return months.pop() if len(months) == 1 else None


def _ranges(text: str, mentions: list[_Mention]) -> list[tuple[_End, _End]]:
    """Each different period once, however often it is written."""
    ranges: list[tuple[_End, _End]] = []
    joined: set[int] = set()
    for index, mention in enumerate(mentions):
        following = mentions[index + 1] if index + 1 < len(mentions) else None
        if following and _JOINED_AFTER.fullmatch(text, mention.end, following.start):
            ranges.append((mention, following))
            joined.add(following.start)
        elif _PRESENT.match(text, mention.end):
            ranges.append((mention, _Open.PRESENT))
        elif _UNREADABLE_AFTER.match(text, mention.end):
            ranges.append((mention, _Open.UNREADABLE))
        elif mention.start not in joined and _UNREADABLE_BEFORE.search(
            text, max(0, mention.start - _BEFORE), mention.start
        ):
            ranges.append((_Open.UNREADABLE, mention))
    different = {(_identity(first), _identity(last)): (first, last) for first, last in ranges}
    return list(different.values())


def _identity(end: _End) -> Hashable:
    return end.date if isinstance(end, _Mention) else end
