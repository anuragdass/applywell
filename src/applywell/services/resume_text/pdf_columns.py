"""The order of a page's runs by where they stand alone, whatever order the file stores them in.

The page is cut along its widest empty strips, columns before bands, until only lines are left.
"""

from collections.abc import Collection, Iterable, Sequence
from operator import attrgetter
from typing import NamedTuple

from applywell.services.resume_text.pdf_gaps import Box, on_one_line

# In points: narrower strips also open between the words of a few lines.
_GUTTER = 8.0
_FEWEST_IN_A_COLUMN = 2


class _Cut(NamedTuple):
    width: float
    before: list[int]
    after: list[int]


def order_by_place(boxes: Sequence[Box], dates: Collection[int]) -> list[int]:
    """`dates` are the runs that say only a date: a column of them belongs to what is beside it."""
    return _Page(boxes, dates).order(list(range(len(boxes))))


class _Page:
    def __init__(self, boxes: Sequence[Box], dates: Collection[int]) -> None:
        self._boxes = boxes
        self._dates = frozenset(dates)
        self._beside = [
            {other for other, box in enumerate(boxes) if on_one_line(box, own)} for own in boxes
        ]

    def order(self, runs: list[int]) -> list[int]:
        cut = self._widest_column_cut(runs) or self._band_cut(runs)
        if cut is None:
            return self._by_line(runs)
        return [*self.order(cut.before), *self.order(cut.after)]

    def _widest_column_cut(self, runs: list[int]) -> _Cut | None:
        extents = [(self._boxes[run].left, self._boxes[run].right, run) for run in runs]
        columns = (
            cut
            for cut in _cuts(extents)
            if cut.width > _GUTTER and self._are_columns(cut.before, cut.after)
        )
        return max(columns, key=attrgetter("width"), default=None)

    def _band_cut(self, runs: list[int]) -> _Cut | None:
        """The widest cut across the page that lets columns appear above or below it."""
        # Measured downwards, so that the upper band comes first.
        extents = [(-self._boxes[run].top, -self._boxes[run].bottom, run) for run in runs]
        for cut in sorted(_cuts(extents), key=attrgetter("width"), reverse=True):
            if self._widest_column_cut(cut.before) or self._widest_column_cut(cut.after):
                return cut
        return None

    def _are_columns(self, left: list[int], right: list[int]) -> bool:
        if min(len(left), len(right)) < _FEWEST_IN_A_COLUMN:
            return False
        if self._only_dates_it(left, right) or self._only_dates_it(right, left):
            return False
        text_left = min(self._boxes[run].left for run in right if run not in self._dates)
        # Dates between two columns end the lines of the first: the cut is on their other side.
        return not any(self._boxes[run].right < text_left for run in right if run in self._dates)

    def _only_dates_it(self, side: list[int], other: list[int]) -> bool:
        """Whether all that stands beside the other side, if anything does, is dates."""
        beside = [run for run in side if not self._beside[run].isdisjoint(other)]
        return self._dates.issuperset(beside or side)

    def _by_line(self, runs: list[int]) -> list[int]:
        lines: list[list[int]] = []
        for run in sorted(runs, key=lambda run: -self._boxes[run].top):
            line = next((line for line in lines if run in self._beside[line[0]]), None)
            if line is None:
                lines.append([run])
            else:
                line.append(run)
        return [
            run for line in lines for run in sorted(line, key=lambda run: self._boxes[run].left)
        ]


def _cuts(extents: Iterable[tuple[float, float, int]]) -> list[_Cut]:
    """Every empty strip between runs that reach from the first number to the second."""
    ordered = sorted(extents)
    runs = [run for *_, run in ordered]
    cuts: list[_Cut] = []
    reached = ordered[0][1]
    for index, (start, end, _) in enumerate(ordered):
        if start > reached:
            cuts.append(_Cut(start - reached, runs[:index], runs[index:]))
        reached = max(reached, end)
    return cuts
