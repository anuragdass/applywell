from itertools import chain
from random import Random

import pytest

from applywell.schemas.resumes import UnclearPage
from applywell.services.resume_text import read_resume
from tests.services.resume_text.files import Line, Page, ending_at, lines_down, pdf

NAME = Line(40, 780, "Asha Testperson")
FIRST_JOB = ("Engineer", "Example Labs", "2021 - 2024", "Built billing for the shop")
SECOND_JOB = ("Analyst", "Sample Works", "2018 - 2021", "Kept the ledgers")
JOBS = (*FIRST_JOB, *SECOND_JOB)
FIRST_COURSE = ("M.Sc. Physics", "Example University", "2016 - 2018")
COURSES = (*FIRST_COURSE, "B.Sc. Physics", "Sample College", "2013 - 2016")
WORK_COLUMN = lines_down(40, 740, "Experience", *JOBS)
STUDY_COLUMN = lines_down(330, 740, "Education", *COURSES)
ROW_BY_ROW = [
    line for y in range(740, 590, -16) for line in (*WORK_COLUMN, *STUDY_COLUMN) if line.y == y
]
TWO_COLUMNS = "\n".join((NAME.text, "Experience", *JOBS, "Education", *COURSES))


def shuffled(lines: list[Line]) -> list[Line]:
    # The same order each time.
    return Random(4).sample(lines, len(lines))  # noqa: S311


def dated_column(x: int) -> list[Line]:
    return [
        Line(x, 740, "2021 - 2024"),
        Line(x, 692, "2018 - 2021"),
        Line(x, 644, "2016 - 2018"),
    ]


UNCLEAR = {
    "two columns stored row by row": ([NAME, *ROW_BY_ROW], TWO_COLUMNS),
    "stored in no order": (shuffled([NAME, *WORK_COLUMN, *STUDY_COLUMN]), TWO_COLUMNS),
    "dates in a column of their own at the left": (
        [
            NAME,
            *dated_column(40),
            *lines_down(160, 740, "Engineer, Example Labs", "Built billing"),
            *lines_down(160, 692, "Analyst, Sample Works", "Kept the ledgers"),
            *lines_down(160, 644, "Clerk, Test Office", "Filed papers"),
        ],
        "Asha Testperson\n"
        "2021 - 2024\tEngineer, Example Labs\nBuilt billing\n"
        "2018 - 2021\tAnalyst, Sample Works\nKept the ledgers\n"
        "2016 - 2018\tClerk, Test Office\nFiled papers",
    ),
    "dates between a column and a sidebar with its own": (
        [
            NAME,
            *dated_column(270),
            *lines_down(40, 740, "Engineer, Example Labs", "Built billing"),
            *lines_down(40, 692, "Analyst, Sample Works", "Kept the ledgers"),
            *lines_down(40, 644, "Clerk, Test Office", "Filed papers"),
            *lines_down(420, 740, "Education", *FIRST_COURSE),
        ],
        "Asha Testperson\n"
        "Engineer, Example Labs\t2021 - 2024\nBuilt billing\n"
        "Analyst, Sample Works\t2018 - 2021\nKept the ledgers\n"
        "Clerk, Test Office\t2016 - 2018\nFiled papers\n"
        "Education\nM.Sc. Physics\nExample University\n2016 - 2018",
    ),
}

CLEAR = {
    "one column": [NAME, *WORK_COLUMN],
    "columns stored one after the other": [NAME, *WORK_COLUMN, *STUDY_COLUMN],
    "dates at the right edge stored beside their jobs": [
        NAME,
        Line(40, 740, "Engineer, Example Labs"),
        ending_at(560, 740, "2021 - 2024"),
        Line(40, 724, "Built billing"),
        Line(40, 700, "Analyst, Sample Works"),
        ending_at(560, 700, "2018 - 2021"),
        Line(40, 684, "Kept the ledgers"),
    ],
    "dates at the right edge that are moved back": [
        ending_at(560, 740, "2021 - 2024"),
        ending_at(560, 700, "2018 - 2021"),
        NAME,
        Line(40, 740, "Engineer, Example Labs"),
        Line(40, 724, "Built billing"),
        Line(40, 700, "Analyst, Sample Works"),
        Line(40, 684, "Kept the ledgers"),
    ],
    "written from the right": [*reversed(WORK_COLUMN), Line(40, 780, "\u05e9\u05dc\u05d5\u05dd")],
}


async def unclear_pages(*pages: list[Line]) -> tuple[UnclearPage, ...]:
    return (await read_resume(pdf(*(Page(lines) for lines in pages)))).unclear_pages


@pytest.mark.parametrize(("lines", "by_place"), UNCLEAR.values(), ids=UNCLEAR)
async def test_a_page_stored_in_another_order_than_it_is_laid_out_is_read_both_ways(
    lines: list[Line], by_place: str
) -> None:
    [page] = await unclear_pages(lines)

    assert page.by_place == by_place
    assert page.stored != by_place
    assert sorted(page.stored.split()) == sorted(by_place.split())


@pytest.mark.parametrize("lines", CLEAR.values(), ids=CLEAR)
async def test_a_page_whose_two_orders_agree_is_read_once(lines: list[Line]) -> None:
    assert await unclear_pages(lines) == ()


async def test_the_place_of_each_unclear_page_in_the_text_is_known() -> None:
    clear = [NAME, *WORK_COLUMN]
    mixed = [NAME, *ROW_BY_ROW]

    resume = await read_resume(pdf(*(Page(lines) for lines in (mixed, clear, [], mixed))))

    first, last = resume.unclear_pages
    assert first.start == 0 < last.start
    for page in (first, last):
        assert resume.text[page.start :].startswith(page.stored)
    assert resume.text.endswith(last.stored)


@pytest.mark.parametrize(("rows", "count"), [(75, 1), (76, 0)])
async def test_a_page_with_more_pieces_than_a_resume_has_is_read_once(
    rows: int, count: int
) -> None:
    columns = [
        [Line(40 + 140 * column, 800 - 10 * row, f"w{row}", size=8) for column in range(4)]
        for row in range(rows)
    ]

    assert len(await unclear_pages(list(chain(*columns)))) == count
