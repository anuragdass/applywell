from collections.abc import Iterator
from itertools import product

import pytest

from applywell.schemas.resume_facts import DropReason, PartialDate
from applywell.services.resume_facts.contacts import find_phones
from applywell.services.resume_facts.dates import (
    ReadDates,
    is_only_dates,
    read_dates,
    writes_a_date,
    written_periods,
)


def shown(dates: ReadDates) -> tuple[str | None, str | None, bool]:
    start, end = (
        None if date is None else f"{date.year}-{date.month}" for date in (dates.start, dates.end)
    )
    return start, end, dates.current


def read(line: str, pointed_at: str = "", *, education: bool = False) -> ReadDates:
    region = None
    if pointed_at:
        start = line.index(pointed_at)
        region = (start, start + len(pointed_at))
    return read_dates(line, region, lone_date_is_an_end=education)


@pytest.mark.parametrize(
    "line",
    [
        "Jan 2019 - Mar 2021",
        "January 2019 to March 2021",
        "Jan. 2019 \u2013 Mar. 2021",
        "01/2019 - 03/2021",
        "1.2019-3.2021",
        "2019-01 - 2021-03",
        "15 January 2019 - 2 March 2021",
        "January 15, 2019 \u2014 March 2nd, 2021",
        "01/15/2019 - 03/31/2021",
        "15/01/2019 - 31/03/2021",
        "15-01-2019 to 31-03-2021",
        "from 2019/01 until 2021/03",
        "Jan 2019 - Mar 2021, Acme, Jan 2019 - Mar 2021",
    ],
)
def test_every_common_way_of_writing_a_range_is_read(line: str) -> None:
    assert shown(read(line)) == ("2019-1", "2021-3", False)


@pytest.mark.parametrize(
    "line",
    [
        "Jan 2019 - Present",
        "Jan 2019 - current",
        "Jan 2019 to now",
        "Jan 2019 - ongoing",
        "Jan 2019 till date",
        "Jan 2019 - Till Date",
        "01/2019 to date",
        "since January 2019",
        "Jan 2019 onwards",
    ],
)
def test_present_type_words_make_a_position_current(line: str) -> None:
    assert shown(read(line)) == ("2019-1", None, True)


@pytest.mark.parametrize(
    "line", ["Jan 2019 - Mar 2021", "Current accounts team, from Jan 2019", "Present at 2019 fair"]
)
def test_nothing_is_current_without_a_present_word_on_the_dates(line: str) -> None:
    assert not read(line).current


@pytest.mark.parametrize("line", ["Jun - Aug 2025", "June to August 2025"])
def test_a_year_written_once_serves_both_months(line: str) -> None:
    assert shown(read(line)) == ("2025-6", "2025-8", False)


@pytest.mark.parametrize("pointed_at", ["Jun", "Aug 2025", "2025"])
def test_pointing_at_part_of_a_range_reads_all_of_it(pointed_at: str) -> None:
    assert shown(read("Intern, Jun - Aug 2025", pointed_at)) == ("2025-6", "2025-8", False)


@pytest.mark.parametrize(
    ("line", "start", "end"),
    [
        ("2019 - 2021", "2019-None", "2021-None"),
        ("Summer 2019 - 2021", "2019-None", "2021-None"),
        ("03/04/2019 - 2021", "2019-None", "2021-None"),
        ("Jan '19 - 2021", "2019-1", "2021-None"),
        ("2011-12 - 2014", None, "2014-None"),
        ("2019-21", "2019-None", None),
        ("2019 - '21", "2019-None", None),
        ("Mar 2019 - 21", "2019-3", None),
        ("2019 - March", "2019-None", None),
    ],
)
def test_nothing_is_added_to_a_date(line: str, start: str | None, end: str | None) -> None:
    dates = read(line, education=True)

    assert shown(dates) == (start, end, False)
    assert (dates.refusal is None) is (start is not None and end is not None)


def test_dates_written_the_wrong_way_round_are_both_refused() -> None:
    dates = read("2021 - 2019")

    assert shown(dates) == (None, None, False)
    assert dates.refusal is DropReason.DATES_OUT_OF_ORDER


LINE = "Cook 2010 - 2011, Chef 2012 - Present"


def test_two_ranges_on_one_line_are_told_apart_only_by_what_is_pointed_at() -> None:
    assert read(LINE).refusal is DropReason.AMBIGUOUS_DATES
    assert read(LINE, LINE).refusal is DropReason.AMBIGUOUS_DATES
    assert shown(read(LINE, "2010 - 2011")) == ("2010-None", "2011-None", False)
    assert shown(read(LINE, "2012 - Present")) == ("2012-None", None, True)


@pytest.mark.parametrize("line", ["Class of 2019", "Expected May 2027", "BBA, 2019"])
def test_a_lone_date_in_education_is_the_end(line: str) -> None:
    dates = read(line, education=True)

    assert dates.start is None
    assert dates.end is not None


def test_a_lone_date_at_work_could_be_either_so_it_is_neither() -> None:
    dates = read("Acme, 2019")

    assert shown(dates) == (None, None, False)
    assert dates.refusal is DropReason.AMBIGUOUS_DATES


def test_a_lone_date_with_a_starting_word_is_the_start() -> None:
    assert shown(read("Joined in March 2020")) == ("2020-3", None, False)


def test_text_without_a_date_reads_as_nothing() -> None:
    assert read("Cook at Acme") == ReadDates()


@pytest.mark.parametrize(
    ("line", "only"),
    [
        ("2019 - 2021", True),
        ("(Jun - Aug 2025)", True),
        ("Expected May 2027", True),
        ("March 2020 to Present", True),
        ("Chef, 2015 - 2018", False),
        ("Cook", False),
        ("Present", False),
    ],
)
def test_a_line_of_dates_alone_is_recognised(line: str, only: bool) -> None:
    assert is_only_dates(line) is only


@pytest.mark.parametrize(
    ("line", "start", "current"),
    [("Jun'18 - Till Date", "2018-6", True), ("Mar '99 - Present", "1999-3", True)],
)
def test_a_year_written_short_after_a_month_is_read(line: str, start: str, current: bool) -> None:
    assert shown(read(line)) == (start, None, current)


@pytest.mark.parametrize("line", ["BSc 2020/21", "BSc 2019/20"])
def test_an_academic_year_gives_no_graduation(line: str) -> None:
    assert shown(read(line, education=True)) == (None, None, False)


def test_a_range_of_dates_is_not_a_phone_number() -> None:
    assert find_phones("01/2019 - 03/2021") == ()


_PIECES = [
    "0",
    "00",
    "1",
    "9",
    "12",
    "13",
    "31",
    "32",
    "99",
    "1899",
    "1900",
    "1937",
    "1949",
    "1950",
    "1999",
    "2000",
    "2019",
    "2099",
    "2100",
    "9999",
    "'18",
    "'49",
    "'50",
    "٢٠١٩",
    "jan",
    "may",
    "sept",
    "december",
    "since",
    "from",
    "to",
    "till",
    "present",
    "onwards",
    "est.",
    "joined",
    "expected",
    "graduated",
    "st",
    "th",
    "-",
    "\u2013",
    "/",
    ".",
    ",",
    "'",
    "(",
    ")",
]
_NUMBERS = [
    "0",
    "00",
    "1",
    "12",
    "13",
    "31",
    "32",
    "99",
    "1899",
    "1949",
    "1950",
    "2019",
    "2099",
    "2100",
]


def generated_texts() -> Iterator[str]:
    """Every pair of pieces that dates are made of, and every three numbers between separators."""
    for first, second in product(_PIECES, repeat=2):
        for joiner in ("", " ", "-", "/", "."):
            yield f"{first}{joiner}{second}"
    for first, second, third in product(_NUMBERS, repeat=3):
        for joiner in ("/", "-", ".", " "):
            yield f"{first}{joiner}{second}{joiner}{third}"
            yield f"May {first}{joiner}{second} to {third}"


def test_no_text_makes_date_reading_raise() -> None:
    for text in generated_texts():
        written_periods(text)
        writes_a_date(text)
        is_only_dates(text)
        for lone_date_is_an_end in (True, False):
            read_dates(text, None, lone_date_is_an_end=lone_date_is_an_end)


@pytest.mark.parametrize("year", ["0000", "1900", "1937", "1949", "2100"])
def test_a_number_outside_the_years_of_a_working_life_is_not_a_date(year: str) -> None:
    for text in (year, f"since {year}", f"May {year}", f"05/{year}", f"May '{year[2:]} {year}"):
        written_periods(text)
    assert not writes_a_date(f"Fed {year} guests")


@pytest.mark.parametrize("text", ["00/00/2019", "00-00-2019"])
def test_a_day_or_month_of_nought_gives_no_month(text: str) -> None:
    assert written_periods(text).lone == {PartialDate(year=2019, month=None)}
