"""Where a PDF page sets words far apart, which its plain text shows as one space."""

from collections.abc import Iterator
from statistics import median_low
from typing import NamedTuple

import pypdfium2
from pypdfium2 import raw

# In letter heights: cell padding is about one, and no usual word space reaches the second.
_WIDE = 0.7
_ALWAYS_WIDE = 2.0
# Over the line's median space: justifying widens all alike, shaped scripts add empty ones.
_STANDS_OUT = 2.5
_NARROWEST_SPACE = 0.15
_FIRST_BEYOND_UTF16_UNIT = 0x10000


class Box(NamedTuple):
    left: float
    bottom: float
    right: float
    top: float

    @property
    def height(self) -> float:
        return self.top - self.bottom

    def covering(self, other: Box) -> Box:
        return Box(
            min(self.left, other.left),
            min(self.bottom, other.bottom),
            max(self.right, other.right),
            max(self.top, other.top),
        )


class Run(NamedTuple):
    """Words of one line with no wide gap between them."""

    # How much text, in UTF-16 units without spaces, stands before it.
    start: int
    end: int
    box: Box


class _Space(NamedTuple):
    """A break between two words of one line."""

    width: float
    height: float


class _Word(NamedTuple):
    start: int
    end: int
    box: Box
    space_before: _Space | None


def runs_by_line(page: pypdfium2.PdfPage, textpage: pypdfium2.PdfTextPage) -> list[list[Run]]:
    """The page's lines in the order of its characters, each cut where words stand far apart."""
    return [_runs(line) for line in _lines(page, textpage)]


def on_one_line(box: Box, other: Box) -> bool:
    shared = min(box.top, other.top) - max(box.bottom, other.bottom)
    return shared > min(box.height, other.height) / 2


def utf16_length(text: str) -> int:
    return len(text.encode("utf-16-le", errors="ignore")) // 2


def _runs(line: list[_Word]) -> list[Run]:
    spaces = [word.space_before for word in line if word.space_before]
    threshold = _threshold(spaces) if spaces else _ALWAYS_WIDE
    runs: list[Run] = []
    for word in line:
        space = word.space_before
        if not runs or (space and space.width >= threshold * space.height):
            runs.append(Run(word.start, word.end, word.box))
        else:
            run = runs[-1]
            runs[-1] = run._replace(end=word.end, box=run.box.covering(word.box))
    return runs


def _threshold(spaces: list[_Space]) -> float:
    usual = median_low(space.width / space.height for space in spaces)
    standing_out = max(_WIDE, _STANDS_OUT * max(usual, _NARROWEST_SPACE))
    return min(standing_out, _ALWAYS_WIDE)


def _lines(page: pypdfium2.PdfPage, textpage: pypdfium2.PdfTextPage) -> Iterator[list[_Word]]:
    page_box = Box(*page.get_bbox())
    line: list[_Word] = []
    position = 0
    before: Box | None = None
    spaced = False
    for index in range(textpage.count_chars()):
        code = raw.FPDFText_GetUnicode(textpage.raw, index)
        if code and chr(code).isspace():
            spaced = True
            continue
        if not code or not _overlaps(Box(*textpage.get_charbox(index)), page_box):
            continue
        box = Box(*textpage.get_charbox(index, loose=True))
        if before is not None and not on_one_line(before, box):
            yield line
            line = []
        end = position + (2 if code >= _FIRST_BEYOND_UTF16_UNIT else 1)
        if before is None or not line or spaced:
            space = _space(before, box) if before is not None and line else None
            line.append(_Word(position, end, box, space))
        else:
            word = line[-1]
            line[-1] = word._replace(end=end, box=word.box.covering(box))
        position = end
        before, spaced = box, False
    if line:
        yield line


def _space(before: Box, box: Box) -> _Space | None:
    height = min(before.height, box.height)
    if height <= 0:
        return None
    return _Space(max(box.left - before.right, before.left - box.right), height)


def _overlaps(box: Box, other: Box) -> bool:
    return (
        box.left <= other.right
        and box.right >= other.left
        and box.bottom <= other.top
        and box.top >= other.bottom
    )
