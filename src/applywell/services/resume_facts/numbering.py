"""The resume as numbered lines: how the model reads it and how its answer points back into it."""

from collections.abc import Sequence
from itertools import pairwise

from applywell.services.resume_facts.text_index import Span


def numbered(text: str) -> str:
    lines = enumerate(text.split("\n"), 1)
    return "\n".join(f"{number}| {line}".rstrip() for number, line in lines)


class Lines:
    def __init__(self, spans: tuple[Span, ...]) -> None:
        self.spans = spans

    def span(self, first: int, last: int) -> Span | None:
        """Lines `first` to `last`, or nothing if the resume has no such lines in that order."""
        if not 1 <= first <= last <= len(self.spans):
            return None
        return Span(self.spans[first - 1].start, self.spans[last - 1].end, line_hyphens_kept=True)

    def run(self, numbers: Sequence[int]) -> Span | None:
        """Lines given one by one, which must follow each other."""
        if not numbers or any(after != before + 1 for before, after in pairwise(numbers)):
            return None
        return self.span(numbers[0], numbers[-1])
