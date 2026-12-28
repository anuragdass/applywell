from collections.abc import Iterable, Mapping, Sequence
from io import BytesIO
from typing import NamedTuple
from zipfile import ZIP_DEFLATED, ZipFile
from zlib import compress

from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter

WORD_NAMESPACES = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
)
RELATIONSHIP_TYPES = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
DOCUMENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
MACRO_DOCUMENT_TYPE = "application/vnd.ms-word.document.macroEnabled.main+xml"


class Line(NamedTuple):
    x: int
    y: int
    text: str
    size: int = 11
    turned: bool = False


class Page(NamedTuple):
    lines: Sequence[Line] = ()
    links: Sequence[str] = ()
    drawing: bytes = b""
    compressed: bool = False


def lines_down(x: int, top: int, *texts: str) -> list[Line]:
    return [Line(x, top - 16 * index, text) for index, text in enumerate(texts)]


def ending_at(right: int, y: int, text: str, size: int = 11) -> Line:
    """A line set against a right edge. Every glyph is half as wide as the letters are high."""
    return Line(right - len(text) * size // 2, y, text, size)


def _stream(content: bytes, extra: bytes = b"") -> bytes:
    return b"<< /Length %d %s>>\nstream\n%s\nendstream" % (len(content), extra, content)


def _unicode_map(characters: Sequence[str]) -> bytes:
    entries = "".join(
        f"<{code:04x}> <{character.encode('utf-16-be').hex()}>\n"
        for code, character in enumerate(characters, start=1)
    )
    return (
        "/CIDInit /ProcSet findresource begin 12 dict begin begincmap "
        "1 begincodespacerange <0000> <ffff> endcodespacerange\n"
        f"{len(characters)} beginbfchar\n{entries}endbfchar\n"
        "endcmap CMapName currentdict /CMap defineresource pop end end"
    ).encode()


def pdf(*pages: Page, ligatures: Sequence[str] = ()) -> bytes:
    """A PDF whose font maps one glyph to each character, or to each listed ligature."""
    texts = [line.text for page in pages for line in page.lines]
    glyphs = [*ligatures, *sorted(set("".join(texts)))]
    codes = {glyph: f"{code:04x}" for code, glyph in enumerate(glyphs, start=1)}

    def encode(text: str) -> str:
        encoded, position = "", 0
        while position < len(text):
            glyph = next((g for g in ligatures if text.startswith(g, position)), text[position])
            encoded += codes[glyph]
            position += len(glyph)
        return encoded

    objects: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>", b"", b"", b"", b""]
    objects[2] = (
        b"<< /Type /Font /Subtype /Type0 /BaseFont /Invented /Encoding /Identity-H "
        b"/DescendantFonts [4 0 R] /ToUnicode 5 0 R >>"
    )
    objects[3] = (
        b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /Invented /DW 500 "
        b"/CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> >>"
    )
    objects[4] = _stream(_unicode_map(glyphs))
    page_numbers: list[int] = []
    for page in pages:
        content = (
            page.drawing
            + "".join(
                f"BT /F1 {line.size} Tf {'0 1 -1 0' if line.turned else '1 0 0 1'} "
                f"{line.x} {line.y} Tm <{encode(line.text)}> Tj ET\n"
                for line in page.lines
            ).encode()
        )
        if page.compressed:
            objects.append(_stream(compress(content), b"/Filter /FlateDecode "))
        else:
            objects.append(_stream(content))
        content_number = len(objects)
        annotations = []
        for link in page.links:
            objects.append(
                b"<< /Type /Annot /Subtype /Link /Rect [0 0 10 10] "
                b"/A << /S /URI /URI (%s) >> >>" % link.encode()
            )
            annotations.append(f"{len(objects)} 0 R")
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_number} 0 R "
            f"/Annots [{' '.join(annotations)}] >>".encode()
        )
        page_numbers.append(len(objects))
    kids = " ".join(f"{number} 0 R" for number in page_numbers)
    objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_numbers)} >>".encode()

    return _document(objects)


def _document(objects: Sequence[bytes]) -> bytes:
    document = bytearray(b"%PDF-1.7\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(document))
        document += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    table = len(document)
    document += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    document += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    document += b"trailer\n<< /Size %d /Root 1 0 R >>\n" % (len(objects) + 1)
    document += b"startxref\n%d\n%%%%EOF\n" % table
    return bytes(document)


def fan_out_pdf(depth: int = 9, fan: int = 10) -> bytes:
    """A small PDF whose page expands into fan**depth drawings of the same text."""
    font = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] "
        b"/Resources << /XObject << /X 6 0 R >> >> /Contents 4 0 R >>",
        _stream(b"/X Do"),
        font,
    ]
    for level in range(depth):
        leaf = level == depth - 1
        resources = b"/Font << /F1 5 0 R >>" if leaf else b"/XObject << /X %d 0 R >>" % (level + 7)
        content = b"BT /F1 11 Tf 50 500 Td (a) Tj ET" if leaf else b"/X Do " * fan
        header = b"/Type /XObject /Subtype /Form /BBox [0 0 612 842] "
        objects.append(_stream(content, header + b"/Resources << %s >> " % resources))
    return _document(objects)


def encrypted(document: bytes, user_password: str, owner_password: str) -> bytes:
    writer = PdfWriter(clone_from=PdfReader(BytesIO(document)))
    writer.encrypt(user_password, owner_password, algorithm="AES-256")
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def paragraph(text: str, properties: str = "") -> str:
    return (
        f"<w:p><w:pPr>{properties}</w:pPr><w:r><w:t xml:space='preserve'>{text}</w:t></w:r></w:p>"
    )


def table(*rows: Sequence[str]) -> str:
    return (
        "<w:tbl>"
        + "".join(
            "<w:tr>" + "".join(f"<w:tc>{cell}</w:tc>" for cell in row) + "</w:tr>" for row in rows
        )
        + "</w:tbl>"
    )


def relationships(*entries: tuple[str, str, str]) -> str:
    items = "".join(
        f'<Relationship Id="{identifier}" Type="{RELATIONSHIP_TYPES}/{kind}" Target="{target}"'
        + (' TargetMode="External"' if kind == "hyperlink" else "")
        + "/>"
        for identifier, kind, target in entries
    )
    return (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f"{items}</Relationships>"
    )


def part(root: str, content: str) -> str:
    return f"<w:{root} {WORD_NAMESPACES}>{content}</w:{root}>"


def content_types(main_type: str = DOCUMENT_TYPE) -> str:
    return (
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="/word/document.xml" ContentType="{main_type}"/></Types>'
    )


type Content = str | bytes | Iterable[bytes]


def archive(parts: Mapping[str, Content], compression: int = ZIP_DEFLATED) -> bytes:
    output = BytesIO()
    with ZipFile(output, "w", compression) as package:
        for name, content in parts.items():
            if isinstance(content, str | bytes):
                package.writestr(name, content)
                continue
            with package.open(name, "w") as entry:
                for chunk in content:
                    entry.write(chunk)
    return output.getvalue()


def docx(
    body: str,
    *,
    main_type: str = DOCUMENT_TYPE,
    links: Sequence[tuple[str, str, str]] = (),
    parts: Mapping[str, Content] | None = None,
) -> bytes:
    return archive(
        {
            "[Content_Types].xml": content_types(main_type),
            "_rels/.rels": relationships(("main", "officeDocument", "word/document.xml")),
            "word/document.xml": part("document", f"<w:body>{body}</w:body>"),
            "word/_rels/document.xml.rels": relationships(*links),
            **(parts or {}),
        }
    )


def scan(*pages: str) -> bytes:
    """A PDF that holds only a picture on each page, with one line of writing in it."""
    pictures = [Image.new("L", (850, 1100), 255) for _ in pages]
    for picture, text in zip(pictures, pages, strict=True):
        ImageDraw.Draw(picture).text((80, 80), text, fill=0, font_size=28)
    file = BytesIO()
    pictures[0].save(file, "PDF", resolution=100, save_all=True, append_images=pictures[1:])
    return file.getvalue()
