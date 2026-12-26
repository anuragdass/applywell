"""Puts `GAP` where a PDF page sets words far apart, which its plain text shows as one space."""

import re
from collections.abc import Iterator
from statistics import median_low
from typing import NamedTuple

import pypdfium2
from pypdfium2 import raw

from applywell.services.resume_text.cleaning import GAP

# In letter heights: cell padding is about one, and no usual word space reaches the second.
_WIDE = 0.7
_ALWAYS_WIDE = 2.0
# Over the line's median space: justifying widens all alike, shaped scripts add empty ones.
_STANDS_OUT = 2.5
_NARROWEST_SPACE = 0.15
_WORD_BREAK = re.compile(r"(\s+)")
_FIRST_BEYOND_UTF16_UNIT = 0x10000


class _Box(NamedTuple):
    left: float
    bottom: float
    right: float
    top: float


class _Space(NamedTuple):
    """A break between two words of one line."""

    # How much text, in UTF-16 units without spaces, stands before it.
    position: int
    width: float
    height: float


def with_gaps(page: pypdfium2.PdfPage, textpage: pypdfium2.PdfTextPage, text: str) -> str:
    """`text` is everything on the page, in the order of the page's characters."""
    wide = frozenset(_wide_positions(page, textpage))
    if not wide:
        return text
    pieces: list[str] = []
    position = 0
    for piece in _WORD_BREAK.split(text):
        if piece.isspace():
            breaks_the_line = "\n" in piece or "\r" in piece
            pieces.append(GAP if position in wide and not breaks_the_line else piece)
        else:
            pieces.append(piece)
            position += len(piece.encode("utf-16-le", errors="ignore")) // 2
    return "".join(pieces)


def _wide_positions(page: pypdfium2.PdfPage, textpage: pypdfium2.PdfTextPage) -> Iterator[int]:
    line: list[_Space] = []
    for space in _spaces(page, textpage):
        if space is None:
            yield from _wide_of(line)
            line = []
        else:
            line.append(space)
    yield from _wide_of(line)


def _wide_of(line: list[_Space]) -> Iterator[int]:
    if not line:
        return
    usual = median_low(space.width / space.height for space in line)
    standing_out = max(_WIDE, _STANDS_OUT * max(usual, _NARROWEST_SPACE))
    threshold = min(standing_out, _ALWAYS_WIDE)
    yield from (space.position for space in line if space.width >= threshold * space.height)


def _spaces(page: pypdfium2.PdfPage, textpage: pypdfium2.PdfTextPage) -> Iterator[_Space | None]:
    """The word breaks in reading order, with None where one line ends and another starts."""
    page_box = _Box(*page.get_bbox())
    position = 0
    before: _Box | None = None
    spaced = False
    for index in range(textpage.count_chars()):
        code = raw.FPDFText_GetUnicode(textpage.raw, index)
        if code and chr(code).isspace():
            spaced = True
            continue
        if not code or not _overlaps(_Box(*textpage.get_charbox(index)), page_box):
            continue
        box = _Box(*textpage.get_charbox(index, loose=True))
        if before is not None:
            if not _on_one_line(before, box):
                yield None
            elif spaced:
                width = max(box.left - before.right, before.left - box.right)
                height = min(before.top - before.bottom, box.top - box.bottom)
                if height > 0:
                    yield _Space(position, width, height)
        position += 2 if code >= _FIRST_BEYOND_UTF16_UNIT else 1
        before, spaced = box, False


def _overlaps(box: _Box, other: _Box) -> bool:
    return (
        box.left <= other.right
        and box.right >= other.left
        and box.bottom <= other.top
        and box.top >= other.bottom
    )


def _on_one_line(box: _Box, other: _Box) -> bool:
    shared = min(box.top, other.top) - max(box.bottom, other.bottom)
    return shared > min(box.top - box.bottom, other.top - other.bottom) / 2
