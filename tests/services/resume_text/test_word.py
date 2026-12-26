import pytest

from applywell.schemas.resumes import ResumeLimits, ResumeProblem
from applywell.services.resume_text import read_resume
from tests.services.resume_text.checks import assert_refused
from tests.services.resume_text.files import (
    MACRO_DOCUMENT_TYPE,
    archive,
    content_types,
    docx,
    paragraph,
    part,
    relationships,
    table,
)

OLE_HEADER = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(504)
BULLET_PROPERTIES = '<w:numPr><w:ilvl w:val="0"/><w:numId w:val="3"/></w:numPr>'


async def test_headings_bullets_tables_and_breaks_are_read_in_order() -> None:
    styles = part(
        "styles",
        '<w:style w:styleId="List"><w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr></w:style>'
        '<w:style w:styleId="Skill"><w:basedOn w:val="List"/></w:style>'
        '<w:style w:styleId="Heading1"/>',
    )
    body = (
        paragraph("Experience", '<w:pStyle w:val="Heading1"/>')
        + paragraph("Built billing", BULLET_PROPERTIES)
        + paragraph("Python", '<w:pStyle w:val="Skill"/>')
        + paragraph("Plain", '<w:pStyle w:val="List"/><w:numPr><w:numId w:val="0"/></w:numPr>')
        + "<w:p><w:r><w:t>Engineer</w:t><w:tab/><w:t>2021</w:t><w:br/><w:t>Example</w:t>"
        "</w:r></w:p>"
        + table(
            [paragraph("Language"), paragraph("Level")], [paragraph("हिन्दी"), paragraph("Native")]
        )
        + table(
            [paragraph("Skills") + paragraph("Go"), paragraph("Work") + paragraph("Example Labs")]
        )
    )

    resume = await read_resume(
        docx(body, links=[("s", "styles", "styles.xml")], parts={"word/styles.xml": styles})
    )

    assert resume.format == "docx"
    assert resume.page_count is None
    assert resume.text == (
        "Experience\n• Built billing\n• Python\nPlain\nEngineer\t2021\nExample\n"
        "Language | Level\nहिन्दी | Native\nSkills\nGo\nWork\nExample Labs"
    )


async def test_headers_footers_and_text_boxes_are_read_once() -> None:
    box = f"<w:txbxContent>{paragraph('In a box')}</w:txbxContent>"
    body = (
        "<w:p><w:r><w:t>Before</w:t></w:r><w:r><mc:AlternateContent>"
        f"<mc:Choice>{box}</mc:Choice><mc:Fallback>{box}</mc:Fallback>"
        "</mc:AlternateContent></w:r></w:p>"
        '<w:sectPr><w:headerReference w:type="first" r:id="h1"/>'
        '<w:headerReference w:type="default" r:id="h2"/>'
        '<w:footerReference w:type="default" r:id="f1"/></w:sectPr>'
    )
    header = part("hdr", paragraph("Asha Testperson") + paragraph("+91 00000 00000"))
    footer = part("ftr", paragraph("asha@example.com"))
    links = [
        ("h1", "header", "header1.xml"),
        ("h2", "header", "header2.xml"),
        ("f1", "footer", "/word/footer1.xml"),
    ]

    resume = await read_resume(
        docx(
            body,
            links=links,
            parts={
                "word/header1.xml": header,
                "word/header2.xml": header,
                "word/footer1.xml": footer,
            },
        )
    )

    assert resume.text == (
        "Asha Testperson\n+91 00000 00000\n\nBefore\nIn a box\n\nasha@example.com"
    )


async def test_link_targets_from_text_pictures_fields_and_headers_are_kept() -> None:
    body = (
        '<w:p><w:hyperlink r:id="a"><w:r><w:t>LinkedIn</w:t></w:r></w:hyperlink></w:p>'
        '<w:p><w:hyperlink r:id="a"><w:r><w:t>Again</w:t></w:r></w:hyperlink></w:p>'
        '<w:p><w:r><w:drawing><a:hlinkClick r:id="b"/></w:drawing></w:r></w:p>'
        "<w:p><w:r><w:instrText> HYPER</w:instrText></w:r>"
        '<w:r><w:instrText>LINK "mailto:asha@example.com" </w:instrText></w:r>'
        "<w:r><w:t>Write to me</w:t></w:r></w:p>"
        "<w:p><w:fldSimple w:instr='HYPERLINK \"https://asha.example.com\"'>"
        "<w:r><w:t>Site</w:t></w:r></w:fldSimple></w:p>"
        '<w:sectPr><w:headerReference r:id="h"/></w:sectPr>'
    )
    header = part(
        "hdr", '<w:p><w:hyperlink r:id="x"><w:r><w:t>Code</w:t></w:r></w:hyperlink></w:p>'
    )
    document = docx(
        body,
        links=[
            ("a", "hyperlink", "https://linkedin.com/in/asha-example"),
            ("b", "hyperlink", "https://example.com/portfolio"),
            ("unused", "hyperlink", "https://example.com/template-leftover"),
            ("h", "header", "header1.xml"),
        ],
        parts={
            "word/header1.xml": header,
            "word/_rels/header1.xml.rels": relationships(
                ("x", "hyperlink", "https://github.com/asha-example")
            ),
        },
    )

    resume = await read_resume(document)

    assert resume.text.partition("Links:\n")[2].splitlines() == [
        "https://github.com/asha-example",
        "https://linkedin.com/in/asha-example",
        "https://example.com/portfolio",
        "mailto:asha@example.com",
        "https://asha.example.com",
    ]
    assert "HYPERLINK" not in resume.text


async def test_tracked_deletions_and_superseded_formatting_are_left_out() -> None:
    body = (
        paragraph("Kept", f"<w:pPrChange><w:pPr>{BULLET_PROPERTIES}</w:pPr></w:pPrChange>")
        + "<w:p><w:del><w:r><w:delText>Gone</w:delText></w:r></w:del>"
        "<w:moveFrom><w:r><w:t>Moved away</w:t></w:r></w:moveFrom>"
        "<w:ins><w:r><w:t>Added</w:t></w:r></w:ins></w:p>"
    )

    resume = await read_resume(docx(body))

    assert resume.text == "Kept\nAdded"


async def test_alignment_tabs_and_special_characters_keep_words_apart() -> None:
    body = (
        "<w:p><w:r><w:t>Asha Testperson</w:t>"
        '<w:ptab w:alignment="right" w:relativeTo="margin" w:leader="none"/>'
        "<w:t>+91 00000 00000</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>e</w:t><w:noBreakHyphen/><w:t>mail</w:t><w:cr/><w:t>Next</w:t></w:r></w:p>"
    )

    resume = await read_resume(docx(body))

    assert resume.text == "Asha Testperson\t+91 00000 00000\ne-mail\nNext"


async def test_footnotes_and_endnotes_follow_the_document() -> None:
    notes = part(
        "footnotes",
        '<w:footnote w:type="separator"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
        f"<w:footnote>{paragraph('A footnote')}</w:footnote>",
    )
    endnotes = part("endnotes", f"<w:endnote>{paragraph('An endnote')}</w:endnote>")

    resume = await read_resume(
        docx(
            paragraph("Body"),
            links=[("f", "footnotes", "footnotes.xml"), ("e", "endnotes", "endnotes.xml")],
            parts={"word/footnotes.xml": notes, "word/endnotes.xml": endnotes},
        )
    )

    assert resume.text == "Body\n\nA footnote\n\nAn endnote"


@pytest.mark.parametrize(
    "target",
    [
        "https://example.com/asha",
        "https://example.com/asha#projects",
        "https://example.com/asha#top",
    ],
    ids=["no fragment", "same fragment", "other fragment"],
)
async def test_the_part_of_a_link_after_the_hash_appears_once(target: str) -> None:
    body = (
        '<w:p><w:hyperlink r:id="a" w:anchor="projects"><w:r><w:t>Projects</w:t></w:r>'
        "</w:hyperlink></w:p>"
    )

    resume = await read_resume(docx(body, links=[("a", "hyperlink", target)]))

    assert resume.text.endswith("Links:\nhttps://example.com/asha#projects")


@pytest.mark.parametrize("kind", ["footnotes", "endnotes"])
async def test_a_listed_note_part_that_is_absent_does_not_spoil_the_rest(kind: str) -> None:
    document = docx(paragraph("Body"), links=[("n", kind, f"{kind}.xml")])

    assert (await read_resume(document)).text == "Body"


def declared(encoding: str) -> bytes:
    content = f'<?xml version="1.0" encoding="{encoding}"?>' + part(
        "document", f"<w:body>{paragraph('Zoe Asha')}</w:body>"
    )
    return docx("", parts={"word/document.xml": content.encode(encoding)})


async def test_the_other_encoding_the_word_format_allows_is_read() -> None:
    assert (await read_resume(declared("utf-16"))).text == "Zoe Asha"


@pytest.mark.parametrize("encoding", ["windows-1252", "cp1251", "koi8-r", "shift_jis", "utf-7"])
async def test_an_encoding_word_never_writes_is_reported_as_damaged(encoding: str) -> None:
    await assert_refused(declared(encoding), ResumeProblem.DAMAGED)


async def test_a_very_long_chain_of_styles_is_resolved_in_time() -> None:
    chain = "".join(
        f'<w:style w:styleId="s{number}"><w:basedOn w:val="s{number - 1}"/></w:style>'
        for number in range(1, 60_000)
    )
    root = (
        '<w:style w:styleId="s0"><w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr></w:style>'
    )
    document = docx(
        paragraph("Python", '<w:pStyle w:val="s59999"/>'),
        links=[("s", "styles", "styles.xml")],
        parts={"word/styles.xml": part("styles", root + chain)},
    )

    resume = await read_resume(document, ResumeLimits(timeout_seconds=8))

    assert resume.text == "• Python"


def with_first_entry_marked_encrypted(document: bytes) -> bytes:
    forged = bytearray(document)
    forged[forged.index(b"PK\x01\x02") + 8] |= 1
    return bytes(forged)


def with_first_entry_corrupted(document: bytes) -> bytes:
    forged = bytearray(document)
    # The local header is 30 bytes and the name; the compressed data follows.
    start = 30 + len("[Content_Types].xml")
    forged[start : start + 8] = b"\xff" * 8
    return bytes(forged)


@pytest.mark.parametrize(
    "document",
    [
        docx("<w:p>"),
        docx("", parts={"word/document.xml": '<?xml version="1.0" encoding="nonsense"?><d/>'}),
        docx('<w:sectPr><w:headerReference r:id="missing"/></w:sectPr>'),
        with_first_entry_marked_encrypted(docx(paragraph("Asha"))),
        with_first_entry_corrupted(docx(paragraph("Asha"))),
    ],
    ids=["broken xml", "unknown encoding", "missing header", "encrypted entry", "bad deflate"],
)
async def test_a_malformed_word_file_is_reported_as_damaged(document: bytes) -> None:
    await assert_refused(document, ResumeProblem.DAMAGED)


async def test_blank_paragraphs_do_not_pile_up() -> None:
    body = paragraph("Asha") + "<w:p/>" * 5 + paragraph("   ") + paragraph("Testperson")

    assert (await read_resume(docx(body))).text == "Asha\nTestperson"


async def test_a_document_of_pictures_has_no_readable_text() -> None:
    await assert_refused(docx("<w:p><w:r><w:drawing/></w:r></w:p>"), ResumeProblem.NO_TEXT)


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        (b"", ResumeProblem.DAMAGED),
        (b"Asha Testperson, engineer", ResumeProblem.UNSUPPORTED_TYPE),
        (b"\x89PNG\r\n\x1a\n" + bytes(64), ResumeProblem.UNSUPPORTED_TYPE),
        (b"{\\rtf1 Asha}", ResumeProblem.UNSUPPORTED_TYPE),
        (archive({"notes.txt": "Asha"}), ResumeProblem.UNSUPPORTED_TYPE),
        (
            docx(paragraph("Asha"), main_type="application/vnd.example.sheet.main+xml"),
            ResumeProblem.UNSUPPORTED_TYPE,
        ),
        (docx(paragraph("Asha"), main_type=MACRO_DOCUMENT_TYPE), ResumeProblem.UNSUPPORTED_TYPE),
        (OLE_HEADER, ResumeProblem.LEGACY_WORD),
        (OLE_HEADER + "EncryptedPackage".encode("utf-16-le"), ResumeProblem.ENCRYPTED),
        (docx(paragraph("Asha"))[:200], ResumeProblem.DAMAGED),
        (archive({"[Content_Types].xml": content_types()}), ResumeProblem.DAMAGED),
    ],
    ids=[
        "empty",
        "text",
        "image",
        "rtf",
        "zip",
        "other office file",
        "macro enabled",
        "legacy word",
        "encrypted word",
        "truncated",
        "missing document",
    ],
)
async def test_anything_else_is_refused_by_its_content(data: bytes, problem: ResumeProblem) -> None:
    await assert_refused(data, problem)
