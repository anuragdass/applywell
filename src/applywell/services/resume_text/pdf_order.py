"""A PDF page's text in its stored order, except for stray text at the right edge.

Some files store what stands at the right edge of a line, such as the dates of a job, far from
the rest of that line. Such text is moved back only from the edge that the page's dates share,
and when in doubt nothing is. Where the order by place alone is another one, both are given.
"""

import re
import unicodedata
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Sequence
from itertools import pairwise
from typing import NamedTuple

import pypdfium2

from applywell.services.resume_text.cleaning import GAP
from applywell.services.resume_text.date_text import holds_a_date_range, says_only_a_date
from applywell.services.resume_text.pdf_columns import order_by_place
from applywell.services.resume_text.pdf_gaps import (
    Box,
    Run,
    on_one_line,
    runs_by_line,
    utf16_length,
)

_WORD_BREAK = re.compile(r"(\s+)")
_RIGHT_TO_LEFT = frozenset({"R", "AL"})
# This many runs that start at one place mark the left edge of a column.
_COLUMN_EDGE_RUNS = 3
# In points.
_ALIGNED = 2.0
# Lines closer than this many of their own heights belong to one stack.
_PAIR_REACH = 1.0
_STACK_REACH = 1.5
# A sidebar at the right starts beyond this share of the width of the text.
_SIDEBAR_START_SHARE = 0.4
# Comparing runs is quadratic at worst, and no resume page comes near this many.
_MOST_RUNS = 1000
# A full page has about a hundred.
_MOST_RUNS_BY_PLACE = 300


class _Piece(NamedTuple):
    """The text of one run, or of several that the text does not separate."""

    separator: str
    text: str
    run: Run | None
    line: int


class PageReadings(NamedTuple):
    stored: str
    # Given only where it is another order.
    by_place: str | None


def read_page(page: pypdfium2.PdfPage, textpage: pypdfium2.PdfTextPage, text: str) -> PageReadings:
    """`text` is everything on the page, in the order of the page's characters.

    Wide breaks within a line become `GAP`.
    """
    lines = runs_by_line(page, textpage)
    pieces = _pieces(text, lines)
    moves = _moves(pieces)
    return PageReadings(_joined(pieces, moves), _text_by_place(pieces, _order(pieces, moves)))


def _pieces(text: str, lines: Sequence[Sequence[Run]]) -> list[_Piece]:
    starts = [
        (run, number, index > 0)
        for number, line in enumerate(lines)
        for index, run in enumerate(line)
    ]
    pieces: list[_Piece] = []
    separator, words, position, following = "", list[str](), 0, 1
    current: Run | None = starts[0][0] if starts else None
    line = 0
    for part in _WORD_BREAK.split(text):
        passed = following
        while following < len(starts) and starts[following][0].start < position:
            following += 1
        if following > passed:
            current = None
        if not part.isspace():
            words.append(part)
            position += utf16_length(part)
        elif following < len(starts) and starts[following][0].start == position:
            pieces.append(_Piece(separator, "".join(words), current, line))
            current, line, within_line = starts[following]
            following += 1
            breaks_the_line = "\n" in part or "\r" in part
            separator = GAP if within_line and not breaks_the_line else part
            words = []
        else:
            words.append(part)
    pieces.append(_Piece(separator, "".join(words), current, line))
    # Text that does not match the page's characters keeps its breaks, but nothing in it moves.
    if starts and (following < len(starts) or position != starts[-1][0].end):
        return [piece._replace(run=None) for piece in pieces]
    return pieces


def _joined(pieces: Sequence[_Piece], moves: dict[int, int]) -> str:
    moved_to = _by_host(moves)
    text: list[str] = []
    inherited: tuple[int, str] | None = None
    for index, piece in enumerate(pieces):
        if index in moves:
            if inherited is None or inherited[0] != piece.line:
                inherited = piece.line, piece.separator
            continue
        separator = piece.separator
        if inherited is not None and inherited[0] == piece.line:
            separator = inherited[1]
        inherited = None
        text.extend((separator, piece.text))
        for moved in moved_to[index]:
            text.extend((GAP, pieces[moved].text))
    return "".join(text)


def _by_host(moves: dict[int, int]) -> defaultdict[int, list[int]]:
    moved_to: defaultdict[int, list[int]] = defaultdict(list)
    for stray, host in moves.items():
        moved_to[host].append(stray)
    return moved_to


def _order(pieces: Sequence[_Piece], moves: dict[int, int]) -> list[int]:
    moved_to = _by_host(moves)
    return [
        placed
        for index in range(len(pieces))
        if index not in moves
        for placed in (index, *moved_to[index])
    ]


def _text_by_place(pieces: Sequence[_Piece], stored_order: list[int]) -> str | None:
    boxes = [piece.run.box for piece in pieces if piece.run]
    if len(boxes) < len(pieces) or len(pieces) > _MOST_RUNS_BY_PLACE:
        return None
    # Its columns and lines are read from the right.
    if any(_is_right_to_left(piece.text) for piece in pieces):
        return None
    dates = {index for index, piece in enumerate(pieces) if says_only_a_date(piece.text)}
    order = order_by_place(boxes, dates)
    if order == stored_order:
        return None
    text = [pieces[order[0]].text]
    for before, index in pairwise(order):
        follows = boxes[index].left >= boxes[before].right - _ALIGNED
        within_line = follows and on_one_line(boxes[before], boxes[index])
        text.extend((GAP if within_line else "\n", pieces[index].text))
    return "".join(text)


def _moves(pieces: Sequence[_Piece]) -> dict[int, int]:
    """Which pieces belong at the end of which others."""
    boxes = {index: piece.run.box for index, piece in enumerate(pieces) if piece.run}
    # In right-to-left text the right edge is where a line begins.
    if len(pieces) > _MOST_RUNS or any(_is_right_to_left(piece.text) for piece in pieces):
        return {}
    strays, places = _stray_candidates(pieces, boxes)
    hosts = {index: box for index, box in boxes.items() if index not in strays}
    edges = _column_edges(hosts.values())
    moves: dict[int, int] = {}
    for stray_index, box in strays.items():
        beside = [
            (other.right, index)
            for index, other in hosts.items()
            if on_one_line(box, other) and other.right <= box.left + _ALIGNED
        ]
        if not beside:
            continue
        right, host = max(beside)
        following_edge = bisect_right(edges, right + _ALIGNED)
        if following_edge == len(edges) or edges[following_edge] >= box.left - _ALIGNED:
            moves[stray_index] = host
    # A place goes only where its date goes.
    return {
        stray_index: host
        for stray_index, host in moves.items()
        if stray_index not in places or places[stray_index] & moves.keys()
    }


def _stray_candidates(
    pieces: Sequence[_Piece], boxes: dict[int, Box]
) -> tuple[dict[int, Box], dict[int, set[int]]]:
    """Runs at the right edge of the dates that do not start where a column starts.

    Those without a date, the places, come with the dates beside them.
    """
    dates = {index for index in boxes if says_only_a_date(pieces[index].text)}
    if not dates:
        return {}, {}
    edge = max(boxes[index].right for index in dates)
    at_edge = {index: box for index, box in boxes.items() if abs(box.right - edge) <= box.height}
    # A period written away from that edge means that the main column carries its own dates.
    if any(holds_a_date_range(piece.text) for i, piece in enumerate(pieces) if i not in at_edge):
        return {}, {}
    places = _places(at_edge, dates)
    wanted = dates | places.keys()
    sidebar = _in_a_sidebar(boxes, dates, at_edge)
    other_lefts = sorted(box.left for index, box in boxes.items() if index not in at_edge)
    strays = {
        index: box
        for index, box in at_edge.items()
        if index in wanted - sidebar and not _is_aligned_with(box.left, other_lefts)
    }
    return strays, places


def _places(boxes: dict[int, Box], dates: set[int]) -> dict[int, set[int]]:
    """Runs without a date that have one on the line above or below, and nothing else there."""
    neighbours: defaultdict[int, set[int]] = defaultdict(set)
    for stack in _stacks(boxes, _PAIR_REACH):
        for above, below in pairwise(stack):
            neighbours[above].add(below)
            neighbours[below].add(above)
    return {
        index: beside
        for index, beside in neighbours.items()
        if index not in dates and beside <= dates
    }


def _in_a_sidebar(boxes: dict[int, Box], dates: set[int], at_edge: dict[int, Box]) -> set[int]:
    """Runs stacked with two lines without a date in a row, such as a heading and a degree.

    Place and date pairs never have that, but a sidebar with its own dates does.
    """
    text_left = min(box.left for box in boxes.values())
    text_right = max(box.right for box in boxes.values())
    start = text_left + _SIDEBAR_START_SHARE * (text_right - text_left)
    first = min(box.left for index, box in at_edge.items() if index in dates)
    edge = max(box.right for index, box in at_edge.items() if index in dates)
    band = {
        index: box
        for index, box in boxes.items()
        if box.left > start and box.right > first and box.left < edge
    }
    return {
        index
        for stack in _stacks(band, _STACK_REACH)
        if any(dates.isdisjoint(pair) for pair in pairwise(stack))
        for index in stack
    }


def _stacks(boxes: dict[int, Box], reach: float) -> list[list[int]]:
    """Runs from the top of the page down, split where the next one is far below."""
    downwards = sorted(boxes, key=lambda index: -boxes[index].top)
    stacks = [downwards[:1]]
    for above, below in pairwise(downwards):
        if boxes[above].bottom - boxes[below].top < reach * boxes[below].height:
            stacks[-1].append(below)
        else:
            stacks.append([below])
    return stacks


def _is_aligned_with(left: float, lefts: Sequence[float]) -> bool:
    following = bisect_right(lefts, left - _ALIGNED)
    return following < len(lefts) and lefts[following] <= left + _ALIGNED


def _column_edges(boxes: Iterable[Box]) -> list[float]:
    lefts = sorted(box.left for box in boxes)
    return [
        first
        for first, last in zip(lefts, lefts[_COLUMN_EDGE_RUNS - 1 :], strict=False)
        if last - first <= _ALIGNED
    ]


def _is_right_to_left(text: str) -> bool:
    return any(unicodedata.bidirectional(character) in _RIGHT_TO_LEFT for character in text)
