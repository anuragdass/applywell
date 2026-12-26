import pytest
from playwright.async_api import async_playwright

from applywell.schemas.resumes import ResumeLimits, ResumeProblem
from applywell.services.resume_text import read_resume
from tests.services.resume_text.checks import assert_refused
from tests.services.resume_text.files import Line, Page, encrypted, lines_down, pdf

RESUME = pdf(Page(lines_down(50, 780, "Asha Testperson", "Experience", "Example Labs")))


async def test_one_column_keeps_headings_bullets_and_line_breaks() -> None:
    document = pdf(
        Page(lines_down(50, 780, "Asha Testperson", "Experience", "• Built billing", "• Ran it")),
        Page(lines_down(50, 780, "Education", "Example Institute")),
    )

    resume = await read_resume(document)

    assert resume.format == "pdf"
    assert resume.page_count == 2
    assert resume.text == (
        "Asha Testperson\nExperience\n• Built billing\n• Ran it\n\nEducation\nExample Institute"
    )


async def test_columns_stay_apart_and_right_aligned_dates_stay_on_their_line() -> None:
    sidebar = lines_down(40, 740, "Skills", "Python", "PostgreSQL")
    main = [
        Line(220, 740, "Engineer, Example Labs"),
        Line(480, 740, "2021 - 2024"),
        Line(220, 724, "Built the billing system"),
    ]

    resume = await read_resume(pdf(Page([*sidebar, *main])))

    assert resume.text == (
        "Skills\nPython\nPostgreSQL\nEngineer, Example Labs\t2021 - 2024\nBuilt the billing system"
    )


async def test_a_two_column_page_printed_by_a_browser_reads_column_by_column() -> None:
    html = """
    <style>body { font-size: 11pt } .page { display: grid; grid-template-columns: 1fr 2fr }</style>
    <h1>Asha Testperson</h1>
    <p><a href="https://github.com/asha-example">GitHub</a></p>
    <div class="page">
      <aside><h2>Skills</h2>
        <ul><li>Efficient office workflows</li><li>Français, café</li></ul>
      </aside>
      <main><h2>Experience</h2><p>Engineer at Example Labs</p><p>Built the billing system</p></main>
    </div>
    """
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page()
        await page.set_content(html)
        document = await page.pdf()
        await browser.close()

    resume = await read_resume(document)

    expected = [
        "Asha Testperson",
        "Skills",
        "Efficient office workflows",
        "Français, café",
        "Experience",
        "Engineer at Example Labs",
        "Built the billing system",
        "https://github.com/asha-example",
    ]
    positions = [resume.text.index(fragment) for fragment in expected]
    assert positions == sorted(positions)


async def test_non_latin_text_and_ligatures_survive() -> None:
    document = pdf(
        Page(lines_down(50, 780, "हिन्दी और अंग्रेज़ी", "Zoë Müller, café", "ﬁnance", "office")),
        ligatures=["ffi"],
    )

    resume = await read_resume(document)

    assert resume.text == "हिन्दी और अंग्रेज़ी\nZoë Müller, café\nfinance\noffice"


async def test_link_targets_are_listed_once_unless_the_text_already_shows_them() -> None:
    links = [
        "https://www.linkedin.com/in/asha-example",
        "https://github.com/asha-example",
        "https://github.com/asha-example/",
        "mailto:asha@example.com",
        "javascript:alert(1)",
        "file:///etc/passwd",
    ]
    lines = lines_down(50, 780, "Asha Testperson", "asha@example.com", "LinkedIn | GitHub")

    resume = await read_resume(pdf(Page(lines, links), Page(lines, links)))

    assert resume.text.endswith(
        "LinkedIn | GitHub\n\nLinks:\n"
        "https://www.linkedin.com/in/asha-example\nhttps://github.com/asha-example"
    )


async def test_links_that_differ_only_in_case_of_path_query_or_spaces_are_all_kept() -> None:
    links = [
        "https://youtube.com/watch?v=AAA",
        "https://youtube.com/watch?v=BBB",
        "https://bit.ly/AbC",
        "https://bit.ly/aBc",
        "https://scholar.google.com/citations?user=abc123",
        "https://example.com/My CV.pdf",
        "tel:+91 00000 00001",
        "https://GitHub.com/asha-example/",
        "mailto:asha@example.com?subject=Hello",
    ]
    lines = lines_down(
        50, 780, "scholar.google.com/citations", "github.com/asha-example", "Asha@Example.com"
    )

    resume = await read_resume(pdf(Page(lines, links)))

    assert resume.text.partition("Links:\n")[2].splitlines() == [
        "https://youtube.com/watch?v=AAA",
        "https://youtube.com/watch?v=BBB",
        "https://bit.ly/AbC",
        "https://bit.ly/aBc",
        "https://scholar.google.com/citations?user=abc123",
        "https://example.com/My%20CV.pdf",
        "tel:+91%2000000%2000001",
    ]


async def test_control_characters_and_repeated_blank_lines_are_removed() -> None:
    document = pdf(Page([Line(50, 780, "As\x00ha\x01\x7f"), Line(50, 100, "Test\x0bperson")]))

    resume = await read_resume(document)

    assert resume.text == "Asha•\nTest\nperson"


async def test_an_owner_password_that_allows_reading_is_no_obstacle() -> None:
    resume = await read_resume(encrypted(RESUME, user_password="", owner_password="owner"))

    assert "Example Labs" in resume.text


async def test_a_password_needed_to_open_is_reported() -> None:
    document = encrypted(RESUME, user_password="secret", owner_password="owner")

    await assert_refused(document, ResumeProblem.ENCRYPTED)


async def test_pages_without_a_text_layer_do_not_hide_the_others() -> None:
    scan = Page(drawing=b"0 0 612 842 re f\n")

    resume = await read_resume(pdf(scan, Page(lines_down(50, 780, "Example Labs")), scan))

    assert resume.text == "Example Labs"
    assert resume.page_count == 3


async def test_a_word_hyphenated_across_lines_keeps_its_hyphen() -> None:
    document = pdf(Page(lines_down(50, 780, "Built the inter-", "national billing system")))

    resume = await read_resume(document)

    assert resume.text == "Built the inter-\nnational billing system"


async def test_text_marked_as_replacing_the_glyphs_is_what_gets_read() -> None:
    hindi = "हिन्दी"
    actual = b"\xfe\xff".hex() + hindi.encode("utf-16-be").hex()
    spans = f"/Span << /ActualText <{actual}> >> BDC BT /F1 11 Tf 50 780 Td <0001> Tj ET EMC\n"

    resume = await read_resume(pdf(Page([Line(50, 700, "Example")], drawing=spans.encode())))

    assert resume.text.split() == [hindi, "Example"]


@pytest.mark.parametrize(
    "document",
    [
        pdf(Page(drawing=b"0 0 612 842 re f\n")),
        pdf(Page(links=["https://example.com/asha"])),
        pdf(Page(lines_down(50, 780, "• — |"))),
    ],
)
async def test_a_document_without_readable_text_is_reported(document: bytes) -> None:
    await assert_refused(document, ResumeProblem.NO_TEXT)


@pytest.mark.parametrize(
    "document", [RESUME[: len(RESUME) // 2], RESUME[:-200], b"%PDF-1.7\nnothing"]
)
async def test_a_truncated_or_broken_document_is_reported(document: bytes) -> None:
    await assert_refused(document, ResumeProblem.DAMAGED)


async def test_the_page_limit_is_inclusive() -> None:
    page = Page(lines_down(50, 780, "Example"))

    assert (await read_resume(pdf(*[page] * 20))).page_count == 20
    await assert_refused(pdf(*[page] * 21), ResumeProblem.TOO_MANY_PAGES)


async def test_more_text_than_the_limit_is_refused() -> None:
    document = pdf(Page(lines_down(50, 780, "Example " * 10, "Example " * 10)))

    await assert_refused(document, ResumeProblem.TOO_LARGE, ResumeLimits(max_characters=100))


async def test_a_table_of_skills_keeps_each_label_apart_from_its_skills() -> None:
    rows = [
        Line(40, 780, "Wood & Joints"),
        Line(140, 780, "Oak, Ash, C+,"),
        Line(140, 764, "No.8 screws, M/T"),
        Line(40, 748, "Finish:"),
        Line(140, 748, "shellac, wax"),
        Line(40, 732, "Glue"),
    ]

    resume = await read_resume(pdf(Page(rows)))

    assert resume.text == (
        "Wood & Joints\tOak, Ash, C+,\nNo.8 screws, M/T\nFinish:\tshellac, wax\nGlue"
    )


def words_at(y: int, space: int, *words: str) -> list[Line]:
    """Words of the invented font, which is half its size of 11 wide, with a set gap between."""
    lines, x = [], 40
    for word in words:
        lines.append(Line(x, y, word))
        x += round(len(word) * 5.5) + space
    return lines


@pytest.mark.parametrize("space", [6, 12])
async def test_a_line_whose_spaces_are_all_stretched_alike_stays_a_sentence(space: int) -> None:
    sentence = ("we", "moved", "the", "old", "system")

    resume = await read_resume(pdf(Page(words_at(780, space, *sentence))))

    assert resume.text == " ".join(sentence)


async def test_a_gap_that_stands_out_from_the_others_on_its_line_is_kept() -> None:
    row = [*words_at(780, 4, "Wood", "Shop"), Line(120, 780, "Saws, Lathe")]

    resume = await read_resume(pdf(Page(row)))

    assert resume.text == "Wood Shop\tSaws, Lathe"


async def test_the_gap_after_a_bullet_is_no_gap_between_cells() -> None:
    row = [Line(40, 780, "•"), Line(80, 780, "Ran the billing system")]

    resume = await read_resume(pdf(Page(row)))

    assert resume.text == "• Ran the billing system"


async def test_characters_beyond_the_first_plane_do_not_move_a_gap() -> None:
    row = [Line(40, 780, "\U0001d400\U0001d401 lead"), Line(200, 780, "Example Labs")]

    resume = await read_resume(pdf(Page(row)))

    assert resume.text == "\U0001d400\U0001d401 lead\tExample Labs"


async def test_a_browser_s_table_is_parted_and_its_sentences_and_hindi_are_not() -> None:
    html = """<meta charset="utf-8">
    <style>body { font: 11pt serif } td { padding: 0 5.4pt }
    p { width: 420px; text-align: justify }</style>
    <table><tr><td>Wood &amp; Joints</td><td>Oak, Ash, M/T</td></tr>
    <tr><td>Finish</td><td>shellac, wax</td></tr></table>
    <p>We moved every one of the older billing services onto the new platform over one long
    summer and then spent the autumn making sure that nothing at all had gone missing.</p>
    <p>हिन्दी और अंग्रेज़ी में काम किया और टीम को संभाला</p>
    """
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page()
        await page.set_content(html)
        document = await page.pdf()
        await browser.close()

    resume = await read_resume(document)

    table, prose = resume.text.split("We moved")
    assert table == "Wood & Joints\tOak, Ash, M/T\nFinish\tshellac, wax\n"
    assert "\t" not in prose
