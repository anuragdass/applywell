from collections import Counter

import pypdfium2
import pytest
from playwright.async_api import async_playwright

from applywell.services.resume_text import read_resume
from applywell.services.resume_text.cleaning import clean_text
from applywell.services.resume_text.date_text import holds_a_date_range, says_only_a_date
from tests.services.resume_text.files import Line, Page, ending_at, lines_down, pdf

EDGE = 560
BULLET = "Rebuilt the settlement service that handles two million payments a day"
NAME = Line(40, 780, "Asha Testperson")
FIRST_JOB = [Line(40, 740, "Engineer, Example Labs"), Line(56, 724, BULLET)]
SECOND_JOB = [Line(40, 700, "Analyst, Sample Works"), Line(56, 684, "Kept the ledgers")]
FIRST_DATES = ending_at(EDGE, 740, "2021 - Present")
SECOND_DATES = ending_at(EDGE, 700, "2018 - 2021")
TWO_JOBS = (
    "Asha Testperson\n"
    "Engineer, Example Labs\t2021 - Present\n"
    f"{BULLET}\n"
    "Analyst, Sample Works\t2018 - 2021\n"
    "Kept the ledgers"
)

STORED_FIRST = [FIRST_DATES, SECOND_DATES, NAME, *FIRST_JOB, *SECOND_JOB]
STORED_LAST = [NAME, *FIRST_JOB, *SECOND_JOB, FIRST_DATES, SECOND_DATES]
SIDEBAR = lines_down(40, 740, "Skills", "Python", "PostgreSQL", "Kafka", "Docker")
MAIN = lines_down(
    220, 740, "Experience at Example Labs", "Built billing", "Ran the on-call rota", "Hired two"
)
RIGHT_COLUMN_WITH_DATES = [
    ending_at(EDGE, 740, "2021 - 2024"),
    ending_at(EDGE, 692, "2018 - 2021"),
    *SIDEBAR,
    Line(220, 740, "Engineer, Example Labs"),
    Line(236, 724, "Built the billing system and ran it for three years"),
    Line(220, 692, "Analyst, Sample Works"),
    Line(236, 676, "Kept the ledgers"),
]

CERTIFICATES = ["Cloud", "Data", "Security", "Go", "Agile"]
EMPLOYERS = [("Example Labs", "Pune"), ("Sample Works", "Berlin")]


def beside_dates(*rows: tuple[int, str, str]) -> list[Line]:
    """Text at the margin with a date or note at the right edge, the latter all stored first."""
    return [
        *(ending_at(EDGE, y, note) for y, _, note in rows),
        *(Line(40, y, text) for y, text, _ in rows),
    ]


ORDERED = {
    "stored first": (STORED_FIRST, TWO_JOBS),
    "stored last": (STORED_LAST, TWO_JOBS),
    "stored just before the text to their left": (
        [NAME, FIRST_DATES, *FIRST_JOB, SECOND_DATES, *SECOND_JOB],
        TWO_JOBS,
    ),
    "stored before the text to their left on a higher baseline": (
        [NAME, ending_at(EDGE, 743, "2021 - Present"), *FIRST_JOB],
        f"Asha Testperson\nEngineer, Example Labs\t2021 - Present\n{BULLET}",
    ),
    "beside a wrapped title": (
        [
            FIRST_DATES,
            Line(40, 740, "Principal Engineer for payments and"),
            Line(40, 727, "settlement, Example Labs"),
            Line(56, 710, BULLET),
        ],
        f"Principal Engineer for payments and\t2021 - Present\nsettlement, Example Labs\n{BULLET}",
    ),
    "a slightly different baseline and size": (
        [
            ending_at(EDGE, 743, "2021 - Present", size=9),
            NAME,
            Line(40, 740, "Example Labs", size=14),
            Line(56, 724, BULLET),
        ],
        f"Asha Testperson\nExample Labs\t2021 - Present\n{BULLET}",
    ),
    "a superscript": (
        [
            ending_at(548, 740, "June 2021"),
            Line(548, 744, "st", size=7),
            Line(40, 740, "Example Labs"),
            Line(56, 724, BULLET),
        ],
        f"Example Labs\tJune 2021st\n{BULLET}",
    ),
    "a column with its own dates at the right edge": (
        RIGHT_COLUMN_WITH_DATES,
        "Skills\nPython\nPostgreSQL\nKafka\nDocker\n"
        "Engineer, Example Labs\t2021 - 2024\n"
        "Built the billing system and ran it for three years\n"
        "Analyst, Sample Works\t2018 - 2021\n"
        "Kept the ledgers",
    ),
    "Hindi": (
        [ending_at(EDGE, 740, "2021 - 2024"), Line(40, 740, "इंजीनियर"), Line(56, 724, BULLET)],
        f"इंजीनियर\t2021 - 2024\n{BULLET}",
    ),
    "five dated lines in a row": (
        beside_dates(
            *((740 - 14 * n, name, f"Jan 20{20 + n}") for n, name in enumerate(CERTIFICATES))
        ),
        "Cloud\tJan 2020\nData\tJan 2021\nSecurity\tJan 2022\nGo\tJan 2023\nAgile\tJan 2024",
    ),
    "a narrower date among equal ones": (
        beside_dates(
            (740, "Engineer, Example Labs", "2021 - 2024"),
            (710, "Analyst, Sample Works", "2018 - 2021"),
            (680, "Clerk, Test Company", "2015 - 2018"),
            (650, "B.Sc., Sample College", "2014"),
        ),
        "Engineer, Example Labs\t2021 - 2024\nAnalyst, Sample Works\t2018 - 2021\n"
        "Clerk, Test Company\t2015 - 2018\nB.Sc., Sample College\t2014",
    ),
    "places paired with the dates under them": (
        beside_dates(
            *(
                row
                for n, (employer, place) in enumerate(EMPLOYERS)
                for row in [
                    (740 - 60 * n, employer, place),
                    (727 - 60 * n, "Engineer", f"202{n} - 202{n + 1}"),
                ]
            )
        ),
        "Example Labs\tPune\nEngineer\t2020 - 2021\nSample Works\tBerlin\nEngineer\t2021 - 2022",
    ),
    "long lines at the right edge under a date": (
        beside_dates(
            (740, "Engineer, Example Labs", "2021 - 2024"),
            (727, "Notes", "Principal consultant to the board on payments and settlement"),
            (714, "More", "Adviser to the steering group on the ledger and its many users"),
        ),
        "Principal consultant to the board on payments and settlement\n"
        "Adviser to the steering group on the ledger and its many users\n"
        "Engineer, Example Labs\t2021 - 2024\nNotes\nMore",
    ),
    "long bullets that reach under the dates": (
        [
            FIRST_DATES,
            NAME,
            Line(40, 740, "Engineer, Example Labs"),
            *lines_down(56, 724, BULLET + " across the region", BULLET + " for a whole year"),
        ],
        "Asha Testperson\nEngineer, Example Labs\t2021 - Present\n"
        f"{BULLET} across the region\n{BULLET} for a whole year",
    ),
    "a middle column that stops short of the dates": (
        [
            FIRST_DATES,
            NAME,
            Line(40, 740, "Engineer, Example Labs"),
            *lines_down(260, 724, "Payments", "Settlement"),
        ],
        "Asha Testperson\nEngineer, Example Labs\t2021 - Present\nPayments\nSettlement",
    ),
    "a note far below the last date": (
        beside_dates(
            (740, "Engineer, Example Labs", "2021 - 2024"),
            (690, "Ran the on-call rota", "Remote"),
        ),
        "Remote\nEngineer, Example Labs\t2021 - 2024\nRan the on-call rota",
    ),
    "a right sidebar beyond the edge of the dates": (
        [
            ending_at(400, 740, "2021 - 2024"),
            ending_at(400, 700, "2018 - 2021"),
            Line(40, 740, "Engineer, Example Labs"),
            Line(40, 700, "Analyst, Sample Works"),
            *lines_down(470, 740, "Skills", "Python", "Kafka"),
        ],
        "Engineer, Example Labs\t2021 - 2024\nAnalyst, Sample Works\t2018 - 2021\n"
        "Skills\nPython\nKafka",
    ),
    "a contact block well above the dates": (
        [
            ending_at(EDGE, 740, "2021 - 2024"),
            ending_at(EDGE, 700, "2018 - 2021"),
            ending_at(EDGE, 824, "asha@example.com"),
            ending_at(EDGE, 811, "Pune, India"),
            NAME,
            *FIRST_JOB,
            *SECOND_JOB,
        ],
        "asha@example.com\nPune, India\n" + TWO_JOBS.replace("2021 - Present", "2021 - 2024"),
    ),
    "a right sidebar in step with the lines of the jobs": (
        [
            ending_at(400, 740, "2021 - 2024"),
            ending_at(400, 700, "2018 - 2021"),
            Line(40, 740, "Engineer, Example Labs"),
            Line(40, 700, "Analyst, Sample Works"),
            *lines_down(470, 732, "Skills", "Python", "Kafka"),
        ],
        "Engineer, Example Labs\t2021 - 2024\nAnalyst, Sample Works\t2018 - 2021\n"
        "Skills\nPython\nKafka",
    ),
    "two dates stored one after the other, the second before its line": (
        [
            NAME,
            ending_at(EDGE, 700, "2018 - 2021"),
            ending_at(EDGE, 743, "2021 - Present"),
            *FIRST_JOB,
            *SECOND_JOB,
        ],
        TWO_JOBS,
    ),
    "a header set further out than the dates": (
        [*STORED_FIRST, ending_at(600, 810, "Curriculum vitae")],
        f"{TWO_JOBS}\nCurriculum vitae",
    ),
    "short forms of dates": (
        beside_dates(
            (740, "Engineer, Example Labs", "Jun '21 - Present"),
            (710, "Analyst, Sample Works", "06/19 - 05/21"),
            (680, "Intern, Test Company", "Summer \u201918"),
            (650, "B.Sc., Sample College", "\u0968\u0966\u0967\u096a - \u0968\u0966\u0967\u096e"),
        ),
        "Engineer, Example Labs\tJun '21 - Present\nAnalyst, Sample Works\t06/19 - 05/21\n"
        "Intern, Test Company\tSummer \u201918\n"
        "B.Sc., Sample College\t\u0968\u0966\u0967\u096a - \u0968\u0966\u0967\u096e",
    ),
    "text outside the visible page": (
        [FIRST_DATES, Line(700, 740, "hidden"), Line(40, 900, "also hidden"), *FIRST_JOB],
        f"Engineer, Example Labs\t2021 - Present\n{BULLET}",
    ),
    "a word hyphenated across lines": (
        [
            FIRST_DATES,
            Line(40, 740, "Engineer on inter-"),
            Line(40, 724, "national billing"),
            Line(56, 708, BULLET),
        ],
        f"Engineer on inter-\t2021 - Present\nnational billing\n{BULLET}",
    ),
}

JOB_WITH_DATE_INSIDE = "Engineer, Example Labs, 2021 - 2024"
MAIN_WITH_DATES_INSIDE = lines_down(
    40,
    740,
    JOB_WITH_DATE_INSIDE,
    "Built billing for the shop",
    "Ran the rota",
    "Analyst, Sample Works, 2018 - 2021",
    "Kept ledgers",
    "Closed the books",
)
DEGREES = ["Education", "M.Sc., Example Uni", "2018 - 2020", "B.Sc., Sample College", "2015 - 2018"]
CERTIFICATE_YEARS = ["Certificates", "Cloud, 2021", "Data, 2020", "2019"]


def right_aligned(texts: list[str], pitch: int = 16) -> list[Line]:
    return [ending_at(EDGE, 740 - pitch * row, text) for row, text in enumerate(texts)]


def centred(texts: list[str]) -> list[Line]:
    """Every glyph is half as wide as the letters are high, which is 11 points here."""
    return [Line(480 - len(text) * 11 // 4, 740 - 16 * row, text) for row, text in enumerate(texts)]


RIGHT_ALIGNED_SIDEBAR = [
    ending_at(EDGE, 740, "Contact"),
    ending_at(EDGE, 727, "asha@example.com"),
    ending_at(EDGE, 690, "Languages"),
    ending_at(EDGE, 650, "Open to relocation"),
    ending_at(EDGE, 610, "Best 2020"),
    ending_at(EDGE, 570, "(555) 555-2019"),
    Line(40, 740, JOB_WITH_DATE_INSIDE),
    Line(40, 727, "Built billing"),
    Line(40, 690, "Ran it"),
    Line(40, 650, "Hired two"),
    Line(40, 610, "Kept books"),
    Line(40, 570, "Wrote reports"),
]

UNCHANGED = {
    "columns sharing baselines, left stored first": [*SIDEBAR, *MAIN],
    "columns sharing baselines, right stored first": [*MAIN, *SIDEBAR],
    "a date of a column alone beside another column": [
        *SIDEBAR,
        Line(220, 740, "Engineer, Example Labs"),
        ending_at(EDGE, 724, "2021 - 2024"),
        *lines_down(220, 708, "Built billing", "Ran it", "Hired two"),
    ],
    "a right-aligned sidebar with its groups apart": RIGHT_ALIGNED_SIDEBAR,
    "a right-aligned sidebar with date ranges": [
        *right_aligned(DEGREES),
        *MAIN_WITH_DATES_INSIDE,
    ],
    "a loosely set sidebar with date ranges": [
        *right_aligned(DEGREES, pitch=28),
        *(Line(40, 740 - 28 * row, "Built billing for the shop") for row in range(len(DEGREES))),
    ],
    "a centred sidebar with date ranges": [*centred(DEGREES), *MAIN_WITH_DATES_INSIDE],
    "a sidebar with the years before each degree": [
        *right_aligned(
            ["Education", "2018 - 2020", "M.Sc., Example Uni", "2015 - 2018", "B.Sc., Test College"]
        ),
        *MAIN_WITH_DATES_INSIDE,
    ],
    "a sidebar with the years after each degree, its heading apart": [
        ending_at(EDGE, 780, "Education"),
        *right_aligned(["M.Sc., Example Uni", "2018 - 2020", "B.Sc., Test College", "2015 - 2018"]),
        *MAIN_WITH_DATES_INSIDE,
    ],
    "a right-aligned sidebar with a bare year": [
        *right_aligned(CERTIFICATE_YEARS),
        *MAIN_WITH_DATES_INSIDE,
    ],
    "a centred sidebar with a bare year": [
        *centred(CERTIFICATE_YEARS),
        *MAIN_WITH_DATES_INSIDE,
    ],
    "a note above a date that has no line of its own": [
        Line(EDGE - 60, 740, "Schooling"),
        ending_at(EDGE, 726, "2016 - 2020"),
        Line(40, 740, "Experience"),
        *lines_down(40, 690, "Engineer, Example Labs", "Built billing"),
    ],
    "a date directly under a contact block": [
        ending_at(EDGE, 727, "2021 - 2024"),
        ending_at(EDGE, 753, "asha@example.com"),
        ending_at(EDGE, 740, "Pune, India"),
        *lines_down(40, 727, "Engineer, Example Labs", "Built billing"),
    ],
    "a date that starts where its column does": [
        *lines_down(430, 740, "B.Sc., Test College", "2016 - 2020"),
        *lines_down(430, 690, "Diploma, Test School", "2012 - 2016"),
        *lines_down(40, 740, "Engineer, Example Labs", "Built billing", "Ran it"),
    ],
    "a date short of the edge of the others": [
        ending_at(EDGE - 30, 700, "2018 - 2021"),
        NAME,
        Line(40, 740, "Engineer, Example Labs"),
        ending_at(EDGE, 740, "2021 - 2024"),
        Line(40, 700, "Analyst, Sample Works"),
    ],
    "a label turned on its side at the edge": [
        Line(EDGE, 725, "2021", turned=True),
        NAME,
        *FIRST_JOB,
    ],
    "right-to-left text": [
        ending_at(EDGE, 740, "2021 - 2024"),
        Line(40, 740, "שלום"),
        Line(56, 724, BULLET),
    ],
    "nothing to the left of it": [ending_at(EDGE, 760, "2021 - 2024"), NAME, *FIRST_JOB],
    "one line": [ending_at(EDGE, 740, "Asha Testperson")],
}

# Its first letters hang off the page, so the page's text and its characters disagree.
HANGING_OFF_THE_PAGE = Line(-10, 600, "हिंदी", size=20)


async def text_of(*pages: list[Line]) -> str:
    return (await read_resume(pdf(*(Page(lines) for lines in pages)))).text


def stored_text(document: bytes) -> str:
    pages = pypdfium2.PdfDocument(document)
    texts = (pages[index].get_textpage().get_text_bounded() for index in range(len(pages)))
    return "\n\n".join(clean_text(text) for text in texts)


@pytest.mark.parametrize(("lines", "expected"), ORDERED.values(), ids=ORDERED.keys())
async def test_stray_text_at_the_right_edge_is_read_on_its_line(
    lines: list[Line], expected: str
) -> None:
    assert await text_of(lines) == expected


@pytest.mark.parametrize("lines", UNCHANGED.values(), ids=UNCHANGED.keys())
async def test_an_ambiguous_or_ordinary_page_keeps_its_stored_order(lines: list[Line]) -> None:
    assert (await text_of(lines)).split() == stored_text(pdf(Page(lines))).split()


@pytest.mark.parametrize(
    "lines",
    [*(lines for lines, _ in ORDERED.values()), *UNCHANGED.values()],
    ids=[*ORDERED.keys(), *UNCHANGED.keys()],
)
async def test_no_character_is_lost_or_repeated(lines: list[Line]) -> None:
    visible = [line for line in lines if "hidden" not in line.text]
    stored = stored_text(pdf(Page(visible))).replace("\x02", "-")

    read = await text_of(lines)

    assert Counter("".join(read.split())) == Counter("".join(stored.split()))


async def test_every_page_is_put_in_order_by_itself() -> None:
    second_page = [
        ending_at(EDGE, 740, "2014 - 2018"),
        Line(40, 740, "B.Tech, Example Institute"),
        Line(56, 724, BULLET),
    ]

    text = await text_of(STORED_FIRST, second_page)

    assert text == f"{TWO_JOBS}\n\nB.Tech, Example Institute\t2014 - 2018\n{BULLET}"


async def test_a_page_with_more_runs_than_any_resume_keeps_its_stored_order() -> None:
    filler = [Line(40 + 18 * (n % 6), 20 + 3 * (n // 6), "a", size=2) for n in range(1100)]

    text = await text_of([FIRST_DATES, NAME, *FIRST_JOB, *filler])

    assert text.startswith("2021 - Present\n")


async def test_right_floated_dates_printed_by_a_browser_stay_with_their_jobs() -> None:
    html = f"""
    <style>body {{ font: 11pt sans-serif }} .r {{ float: right }}</style>
    <h1>Asha Testperson</h1>
    <p><b>Engineer</b>, Example Labs <span class="r">Aug 2021 - Present</span></p>
    <ul><li>{BULLET}, with half the servers it needed before the change.</li></ul>
    <p><b>Analyst</b>, Sample Works <span class="r">Jul 2018 - Jul 2021</span></p>
    <ul><li>Kept the ledgers</li></ul>
    """
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page()
        await page.set_content(html)
        document = await page.pdf()
        await browser.close()

    lines = (await read_resume(document)).text.splitlines()

    assert lines[0] == "Asha Testperson"
    assert "Engineer, Example Labs\tAug 2021 - Present" in lines
    assert "Analyst, Sample Works\tJul 2018 - Jul 2021" in lines


async def test_text_that_cannot_be_matched_keeps_its_gaps_and_its_order() -> None:
    lines = [
        FIRST_DATES,
        NAME,
        Line(40, 740, "Engineer, Example Labs"),
        Line(40, 700, "Analyst"),
        ending_at(EDGE, 700, "Remote"),
        HANGING_OFF_THE_PAGE,
    ]

    text = await text_of(lines)

    assert text.startswith("2021 - Present\nAsha Testperson\n")
    assert "Analyst\tRemote" in text


@pytest.mark.parametrize(
    "text",
    [
        "2021",
        "2014 - 2018",
        "Jan 2021 \u2013 Present",
        "(Expected May 2025)",
        "Sept. 1st, 2019 to date",
        "03/2019 - 04/2021",
        "Jun '19",
        "06/19",
        "Since 2020",
        "Q3 2021",
    ],
)
def test_a_date_is_told_by_its_form(text: str) -> None:
    assert says_only_a_date(text)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "19",
        "Jun 19",
        "10/12",
        "Present",
        "Pune",
        "Best 2020",
        "Engineer, 2021",
        "(555) 555-2019",
        "+44 20 7946 2019",
        "Pune 411 001",
        "asha2019@example.com",
    ],
)
def test_anything_else_is_no_date(text: str) -> None:
    assert not says_only_a_date(text)


@pytest.mark.parametrize(
    "text",
    [
        "Engineer, Example Labs, 2021 - 2024",
        "Jan 2019 \u2013 Present",
        "03/2019 - 04/2021",
        "Volunteer 2015 to 2019",
        "Jun '19 - May '21",
        "2019 - till date",
    ],
)
def test_a_period_is_found_inside_other_text(text: str) -> None:
    assert holds_a_date_range(text)


@pytest.mark.parametrize(
    "text", ["Clerk, 2016", "2021", "Pune 411 001 - 2019", "Present", "+91 90000 - 00000"]
)
def test_one_date_alone_is_no_period(text: str) -> None:
    assert not holds_a_date_range(text)
