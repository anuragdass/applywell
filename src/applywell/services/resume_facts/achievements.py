"""Keeps of the awards, publications and other achievements those that the resume writes."""

from collections.abc import Collection, Iterable, Iterator
from itertools import pairwise, takewhile

from applywell.schemas.profile import EVIDENCE_MAX_LENGTH
from applywell.schemas.resume_facts import Doubt, DoubtedFact, DropReason, FactPart
from applywell.services.comparable_text import comparison_key
from applywell.services.quoting.text_index import Areas, Span, wraps
from applywell.services.resume_facts.bullets import (
    may_go_on,
    opens_a_bullet,
    written_without_mark,
)
from applywell.services.resume_facts.dates import is_only_dates
from applywell.services.resume_facts.headings import Section
from applywell.services.resume_facts.proof import Proof, unique
from applywell.services.resume_text.cleaning import GAP


class Achievements:
    """`kept_lines` are what other facts already say, such as a point about a job, and
    `kept_names` the names of certificates."""

    def __init__(
        self, proof: Proof, kept_lines: Collection[Span], kept_names: Collection[str]
    ) -> None:
        self.proof = proof
        self.kept_lines = Areas(tuple(kept_lines))
        self.kept_names = frozenset(map(comparison_key, kept_names))
        self.lines = tuple(
            proof.index.text[span.start : span.end].strip() for span in proof.lines.spans
        )

    def check(self, claims: Iterable[list[int]]) -> tuple[DoubtedFact, ...]:
        claimed = [part for numbers in claims for part in self._one_for_each_bullet(numbers)]
        answered = {number for numbers in claimed for number in numbers}
        kept: list[DoubtedFact] = []
        for numbers in claimed:
            whole = self._with_its_wrapped_lines(numbers, answered)
            answered.update(whole)
            found = self._achievement(whole, answered)
            if isinstance(found, DropReason):
                self.proof.drop(FactPart.ACHIEVEMENT, found)
            elif found:
                kept.append(found)
        self._count_unread(answered)
        return unique(kept, lambda fact: comparison_key(fact.value))

    def _achievement(
        self, numbers: list[int], answered: Collection[int]
    ) -> DoubtedFact | DropReason | None:
        """Nothing for what another fact says already."""
        span = self.proof.lines.run(numbers)
        if (
            not span
            or span.end - span.start > EVIDENCE_MAX_LENGTH
            or self.proof.index.is_excluded(span)
        ):
            return DropReason.WRONG_PLACE
        value = written_without_mark(self.proof.index.written(span))
        if self.kept_lines.overlap(span) or comparison_key(value) in self.kept_names:
            return None
        if is_only_dates(value) or not any(map(str.isalpha, value)):
            return DropReason.WRONG_KIND
        if self.proof.states_private_matter(span, value):
            return DropReason.PRIVATE_DETAIL
        doubts = () if self._reads_as_one(numbers, answered) else (Doubt.MAY_NOT_BE_WHOLE,)
        return DoubtedFact(value=value, evidence=self.proof.evidence(span), doubts=doubts)

    def _one_for_each_bullet(self, numbers: list[int]) -> list[list[int]]:
        """A mark opens the next one, whatever was joined to it, and a heading is none."""
        parts: list[list[int]] = []
        for number in numbers:
            written = 0 < number <= len(self.lines)
            if written and self.proof.sections[number - 1]:
                continue
            if not parts or (written and opens_a_bullet(self.lines[number - 1])):
                parts.append([])
            parts[-1].append(number)
        return parts

    def _with_its_wrapped_lines(self, numbers: list[int], answered: Collection[int]) -> list[int]:
        whole = list(numbers)
        while self._is_open(whole[-1] + 1, answered) and wraps(*self._pair(whole[-1])):
            whole.append(whole[-1] + 1)
        return whole

    def _reads_as_one(self, numbers: list[int], answered: Collection[int]) -> bool:
        """Whether the text shows that nothing is joined to it, and that it is not cut off."""
        apart = (self.lines[number - 1].rpartition(GAP) for number in numbers)
        if any(gap and not is_only_dates(cell) for _, gap, cell in apart):
            return False
        width = self.proof.index.block_width(self.proof.lines.spans[numbers[0] - 1].start)
        if not all(
            wraps(*self._pair(number)) or may_go_on(*self._pair(number), width)
            for number, _ in pairwise(numbers)
        ):
            return False
        last = numbers[-1]
        return not (self._is_open(last + 1, answered) and may_go_on(*self._pair(last), width))

    def _pair(self, number: int) -> tuple[str, str]:
        return self.lines[number - 1], self.lines[number]

    def _is_open(self, number: int, answered: Collection[int]) -> bool:
        """Whether the line can go on what stands before it."""
        if not 1 < number <= len(self.lines) or number in answered:
            return False
        line = self.lines[number - 1]
        return bool(line) and not opens_a_bullet(line) and not self.proof.sections[number - 1]

    def _count_unread(self, answered: Collection[int]) -> None:
        """The bullets under a heading of achievements that no fact stands for, or one for a
        section of which nothing at all was read."""
        for section in self._sections():
            unread = [
                number
                for number in section
                if number not in answered
                and not self.kept_lines.overlap(self.proof.lines.spans[number - 1])
            ]
            bullets = [number for number in unread if opens_a_bullet(self.lines[number - 1])]
            for _ in bullets or (unread[:1] if unread == section else []):
                self.proof.drop(FactPart.ACHIEVEMENT, DropReason.LIST_NOT_READ)

    def _sections(self) -> Iterator[list[int]]:
        """The written lines under each heading of achievements, up to the next heading."""
        opened = self.proof.sections
        for heading, section in enumerate(opened, 1):
            if section is Section.ACHIEVEMENTS:
                below = range(heading + 1, len(opened) + 1)
                under = takewhile(lambda number: not opened[number - 1], below)
                yield [number for number in under if self.lines[number - 1]]
