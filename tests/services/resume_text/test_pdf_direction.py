import pytest
from playwright.async_api import async_playwright
from pypdfium2 import raw

from applywell.schemas.resumes import ResumeLimits, ResumeProblem
from applywell.services.resume_text import read_resume
from applywell.services.resume_text.errors import ResumeTextError
from applywell.services.resume_text.pdf import read_pdf
from tests.services.resume_text.files import Line, Page, ending_at, pdf

BULLET = "Rebuilt the settlement service that handles two million payments a day"
SIZE = 10
RIGHT_EDGE = 560


def drawn_alone(x: int, y: int, text: str) -> list[Line]:
    """One text object for each glyph and none for a space, as browsers print some fonts."""
    return [
        Line(x + index * SIZE // 2, y, character, SIZE)
        for index, character in enumerate(text)
        if character != " "
    ]


def dates_at_the_edge(y: int, text: str) -> list[Line]:
    return drawn_alone(ending_at(RIGHT_EDGE, y, text, SIZE).x, y, text)


SPLIT_BY_THE_GUESS = [
    *drawn_alone(40, 780, "Asha Testperson"),
    *drawn_alone(40, 764, "Engineer, Example Labs"),
    *dates_at_the_edge(764, "Aug 2021 - Present"),
    *drawn_alone(40, 750, "Kept the ledgers"),
]
WHOLE = "Asha Testperson\nEngineer, Example Labs\tAug 2021 - Present\nKept the ledgers"


async def text_of(document: bytes) -> str:
    return (await read_resume(document)).text


async def test_words_beside_right_edge_dates_stay_whole_when_glyphs_are_drawn_alone() -> None:
    assert await text_of(pdf(Page(SPLIT_BY_THE_GUESS))) == WHOLE


async def test_a_long_turned_text_drawn_first_does_not_keep_the_words_split() -> None:
    stamp = Line(20, 60, "CONFIDENTIAL DRAFT", 40, turned=True)

    text = await text_of(pdf(Page([stamp, *SPLIT_BY_THE_GUESS])))

    assert set(WHOLE.splitlines()) <= set(text.splitlines())


async def test_a_heading_stacked_beside_whole_lines_stays_one_word() -> None:
    body = [
        Line(80, 780, "Asha Testperson"),
        Line(80, 754, "Engineer, Example Labs"),
        ending_at(RIGHT_EDGE, 754, "2021 - 2024"),
        Line(80, 728, "Kept the ledgers"),
        Line(80, 702, "Analyst, Sample Works"),
        ending_at(RIGHT_EDGE, 702, "2018 - 2021"),
        Line(80, 676, "Closed the books"),
    ]
    heading = [Line(30, 780 - 13 * index, letter) for index, letter in enumerate("EXPERIENCE")]

    text = await text_of(pdf(Page([*body, *heading])))

    assert "EXPERIENCE" in text.splitlines()


@pytest.mark.parametrize("call", ["FPDFText_SetText", "FPDFPageObjMark_SetStringParam"])
def test_an_object_that_cannot_be_prepared_is_freed_and_the_file_refused(
    monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    freed: list[raw.FPDF_PAGEOBJECT] = []
    destroy = raw.FPDFPageObj_Destroy

    def record_and_destroy(page_object: raw.FPDF_PAGEOBJECT) -> None:
        freed.append(page_object)
        destroy(page_object)

    monkeypatch.setattr(raw, call, lambda *arguments: 0)
    monkeypatch.setattr(raw, "FPDFPageObj_Destroy", record_and_destroy)

    with pytest.raises(ResumeTextError) as refused:
        read_pdf(pdf(Page(SPLIT_BY_THE_GUESS)), ResumeLimits())

    assert refused.value.problem is ResumeProblem.DAMAGED
    assert len(freed) == 1


async def test_writing_that_runs_down_the_page_keeps_its_columns() -> None:
    columns = {300: "CURRICULUM", 270: "VITAE"}
    lines = [
        Line(x, 700 - index * SIZE, character, SIZE)
        for x, column in columns.items()
        for index, character in enumerate(column)
    ]

    text = await text_of(pdf(Page(lines)))

    assert text == "\n".join(columns.values())


async def test_right_floated_dates_printed_by_a_browser_leave_every_word_whole() -> None:
    html = f"""
    <style>body {{ font: 10pt sans-serif }} .r {{ float: right }}</style>
    <h1>Asha Testperson</h1>
    <p>Engineer, Example Labs <span class="r">Aug 2021 - Present</span></p>
    <ul><li>{BULLET}</li></ul>
    <p>Analyst, Sample Works <span class="r">Jul 2018 - Jul 2021</span></p>
    """
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page()
        await page.set_content(html)
        document = await page.pdf(scale=0.8)
        await browser.close()

    assert (await text_of(document)).splitlines() == [
        "Asha Testperson",
        "Engineer, Example Labs\tAug 2021 - Present",
        BULLET,
        "Analyst, Sample Works\tJul 2018 - Jul 2021",
    ]
