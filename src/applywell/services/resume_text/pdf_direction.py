"""Has PDFium read a page whose text runs across as running across.

PDFium guesses a page's direction from how much of its width and height the text covers, and
judges every glyph drawn alone by that guess. Short lines beside dates at the right edge pass for
vertical writing, which splits words and loses spaces. There is no setting for the direction, so
a line across the whole width that contributes no text is added in memory.
"""

from collections import Counter
from collections.abc import Iterator
from ctypes import addressof, byref, c_double, c_ushort
from itertools import pairwise
from typing import NamedTuple

import pypdfium2
from pypdfium2 import raw

# In points: glyphs of one baseline, or of one column, differ by less.
_LEVEL = 0.5
# At a font size of 1, scaled by a fiftieth of the page's width, this is wider than the page.
_RULER_TEXT = "M" * 100
_RULER_SCALE_SHARE = 1 / 50
# Puts the baseline below the page, so that no text of the page shares it, and the top inside.
_RULER_HEIGHT = 10.0
_RULER_BASELINE = -5.0
# PDFium takes no text from an object whose ActualText has nothing printable in it.
_UNPRINTABLE = b"\t"
# PDFium takes a page's line height from its first text object, which a large one would distort.
_FIRST = 0


class _Glyph(NamedTuple):
    x: float
    y: float
    text_object: int


def get_textpage(pdf: pypdfium2.PdfDocument, page: pypdfium2.PdfPage) -> pypdfium2.PdfTextPage:
    textpage = page.get_textpage()
    if not _runs_across(textpage):
        return textpage
    textpage.close()
    _add_ruler(pdf, page)
    return page.get_textpage()


def _runs_across(textpage: pypdfium2.PdfTextPage) -> bool:
    """Whether glyphs drawn alone follow one another along lines more than down columns.

    PDFium works out the direction of longer text objects itself, so their glyphs do not count.
    """
    sizes: Counter[int] = Counter()
    glyphs: list[_Glyph] = []
    for index, text_object in _drawn(textpage):
        sizes[text_object] += 1
        glyphs.extend(_visible(textpage, index, text_object))
    across = down = 0
    for glyph, following in pairwise(glyphs):
        same_object = glyph.text_object == following.text_object
        if same_object or min(sizes[glyph.text_object], sizes[following.text_object]) > 1:
            continue
        level = abs(following.y - glyph.y) <= _LEVEL
        upright = abs(following.x - glyph.x) <= _LEVEL
        across += level and not upright
        down += upright and not level
    return across > down


def _drawn(textpage: pypdfium2.PdfTextPage) -> Iterator[tuple[int, int]]:
    """Each character that the page draws, with the address of the text object that draws it."""
    for index in range(textpage.count_chars()):
        if raw.FPDFText_IsGenerated(textpage.raw, index):
            continue
        text_object = raw.FPDFText_GetTextObject(textpage.raw, index)
        if text_object:
            yield index, addressof(text_object.contents)


def _visible(textpage: pypdfium2.PdfTextPage, index: int, text_object: int) -> Iterator[_Glyph]:
    x, y = c_double(), c_double()
    if chr(raw.FPDFText_GetUnicode(textpage.raw, index)).isspace():
        return
    if raw.FPDFText_GetCharOrigin(textpage.raw, index, byref(x), byref(y)):
        yield _Glyph(x.value, y.value, text_object)


def _add_ruler(pdf: pypdfium2.PdfDocument, page: pypdfium2.PdfPage) -> None:
    ruler = raw.FPDFPageObj_NewTextObj(pdf.raw, b"Helvetica", 1.0)
    encoded = f"{_RULER_TEXT}\0".encode("utf-16-le")
    text = (c_ushort * (len(encoded) // 2)).from_buffer_copy(encoded)
    mark = raw.FPDFPageObj_AddMark(ruler, b"Span")
    if not (
        raw.FPDFText_SetText(ruler, text)
        and raw.FPDFPageObjMark_SetStringParam(pdf.raw, ruler, mark, b"ActualText", _UNPRINTABLE)
    ):
        raw.FPDFPageObj_Destroy(ruler)
        raise _direction_not_set()
    scale = page.get_width() * _RULER_SCALE_SHARE
    raw.FPDFPageObj_Transform(ruler, scale, 0, 0, _RULER_HEIGHT, 0, _RULER_BASELINE)
    # PDFium takes the object over here, and destroys it itself if it cannot insert it.
    if not raw.FPDFPage_InsertObjectAtIndex(page.raw, ruler, _FIRST):
        raise _direction_not_set()


def _direction_not_set() -> pypdfium2.PdfiumError:
    return pypdfium2.PdfiumError("The direction of a page's text could not be set.")
