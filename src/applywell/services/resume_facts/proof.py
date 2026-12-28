"""The resume text, what a claim must show on its lines, and a count of what could not."""

from collections.abc import Callable, Hashable, Iterable
from functools import cached_property

from applywell.schemas.profile import EVIDENCE_MAX_LENGTH
from applywell.schemas.resume_facts import DroppedFact, DropReason, Evidence, FactPart
from applywell.services.quoting.instructions import find_orders
from applywell.services.quoting.numbering import Lines
from applywell.services.quoting.text_index import Span, TextIndex
from applywell.services.resume_facts.headings import Section, heading_of
from applywell.services.resume_facts.private import is_statement, without_statements
from applywell.services.resume_facts.wording import (
    holds_several_fields,
    without_enclosing_brackets,
)


class Proof:
    def __init__(self, text: str) -> None:
        orders = find_orders(text)
        self.index = TextIndex(text, excluded=orders)
        self.lines = Lines(self.index.all_lines())
        self.public = without_statements(text)
        self.instructions_found = bool(orders)
        self.dropped: list[DroppedFact] = []

    @cached_property
    def sections(self) -> tuple[Section | None, ...]:
        """What each line opens, if it is a heading."""
        text = self.index.text
        return tuple(heading_of(text[span.start : span.end].strip()) for span in self.lines.spans)

    def is_among_achievements(self, number: int) -> bool:
        """Whether the last heading above a line is one of achievements."""
        above = (section for section in reversed(self.sections[: number - 1]) if section)
        return next(above, None) is Section.ACHIEVEMENTS

    def drop(self, part: FactPart, reason: DropReason) -> None:
        self.dropped.append(DroppedFact(part=part, reason=reason))

    def evidence(self, span: Span) -> Evidence:
        """The text as written, without statements about pay or the right to work."""
        end = min(span.end, span.start + EVIDENCE_MAX_LENGTH)
        return Evidence(text=self.public[span.start : end], start=span.start, end=end)

    def line(self, part: FactPart, number: int) -> Span | None:
        if not (span := self.lines.span(number, number)):
            self.drop(part, DropReason.WRONG_PLACE)
        return span

    def states_private_matter(self, place: Span, written: str) -> bool:
        text = self.index.text[place.start : place.end]
        return is_statement(written) or self.public[place.start : place.end] != text

    def value(self, part: FactPart, value: str, span: Span) -> str | None:
        """The value as those lines write it, preferably where no line break has to be read over.
        A break that need not be a wrapped line is for the caller to mark as a doubt."""
        if not value:
            return None
        place = self.index.find_words(value, span) or self.index.find_broken_words(value, span)
        if not place:
            self.drop(part, DropReason.VALUE_NOT_ON_LINES)
            return None
        written = self.index.written(place)
        if self.states_private_matter(place, written):
            self.drop(part, DropReason.PRIVATE_DETAIL)
            return None
        if holds_several_fields(written):
            self.drop(part, DropReason.MORE_THAN_ONE_FACT)
            return None
        return without_enclosing_brackets(written)


def unique[ItemT](items: Iterable[ItemT], key: Callable[[ItemT], Hashable]) -> tuple[ItemT, ...]:
    kept: dict[Hashable, ItemT] = {}
    for item in items:
        kept.setdefault(key(item), item)
    return tuple(kept.values())
