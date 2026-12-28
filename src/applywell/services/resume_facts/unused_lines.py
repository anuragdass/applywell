"""Which lines of a resume no kept fact stands on, so that what was missed can be seen."""

import re
from bisect import bisect_right
from collections.abc import Iterable, Iterator
from itertools import groupby

from applywell.schemas.resume_facts import (
    CheckedResume,
    EmploymentFact,
    Evidence,
    Fact,
    UnusedLines,
)
from applywell.services.comparable_text import comparison_key
from applywell.services.listed_names import split_list
from applywell.services.quoting.text_index import Span
from applywell.services.resume_facts.dates import is_only_dates, writes_a_date
from applywell.services.resume_facts.headings import heading_of
from applywell.services.resume_facts.proof import Proof
from applywell.services.resume_facts.skill_lines import SEPARATORS
from applywell.services.resume_text.cleaning import GAP

_PAGE_NUMBER = re.compile(r"(?:page\s*)?\d{1,3}(?:\s*(?:of|/)\s*\d{1,3})?", re.IGNORECASE)


def find_unused_lines(
    proof: Proof, checked: CheckedResume, subheadings: frozenset[int]
) -> tuple[UnusedLines, ...]:
    """The lines that say something and that no kept fact uses, by the heading they stand under.

    A line that writes a date is used only if what stands there was kept with a date."""
    texts = [proof.public[span.start : span.end] for span in proof.lines.spans]
    headings = [number for number, text in enumerate(texts, 1) if _opens_what_follows(text)]
    use = _Use(proof, checked)
    unused = [
        number
        for number, text in enumerate(texts, 1)
        if number not in subheadings and _says_something(text) and not use.reaches(number, text)
    ]
    return tuple(
        UnusedLines(heading=headings[above - 1] if above else None, numbers=tuple(numbers))
        for above, numbers in groupby(unused, key=lambda number: bisect_right(headings, number))
    )


class _Use:
    """Which lines the kept facts stand on."""

    def __init__(self, proof: Proof, checked: CheckedResume) -> None:
        self.proof = proof
        self.whole = self._numbers(fact.evidence for fact in _standing_alone(checked))
        self.named: set[int] = set()
        self.dated: set[int] = set()
        self.values: set[str] = {comparison_key(fact.value) for fact in _standing_alone(checked)}
        for job in checked.experience:
            self._use_job(job)
        for study in checked.education:
            self._use_values(
                (study.institution, study.degree, study.field, study.result), study.evidence
            )
            if study.start or study.end:
                self.dated |= self._numbers([study.evidence])
        if home := checked.residence:
            self.whole |= self._numbers([home.evidence])
        self.whole |= self._numbers(link.evidence for link in checked.links)

    def reaches(self, number: int, line: str) -> bool:
        if number in self.whole or self._repeats_what_is_kept(line):
            return True
        if number in self.named:
            return number in self.dated or not writes_a_date(line)
        return number in self.dated and is_only_dates(line)

    def _repeats_what_is_kept(self, line: str) -> bool:
        pieces = split_list(line, SEPARATORS + GAP)
        return bool(pieces) and all(comparison_key(piece) in self.values for piece in pieces)

    def _use_job(self, job: EmploymentFact) -> None:
        self._use_values((job.employer,), job.evidence)
        for position in job.positions:
            self._use_values((position.title, position.location), position.evidence)
            if position.start or position.end or position.current:
                self.dated |= self._numbers([position.evidence, job.evidence])

    def _use_values(self, values: Iterable[str | None], evidence: Evidence) -> None:
        within = _span(evidence)
        index = self.proof.index
        for value in filter(None, values):
            self.values.add(comparison_key(value))
            if place := index.find_words(value, within) or index.find_broken_words(value, within):
                self.named |= self._touched(place)

    def _numbers(self, evidences: Iterable[Evidence]) -> set[int]:
        return {number for evidence in evidences for number in self._touched(_span(evidence))}

    def _touched(self, place: Span) -> set[int]:
        return set(range(self._number(place.start), self._number(place.end) + 1))

    def _number(self, position: int) -> int:
        return bisect_right(self.proof.lines.spans, position, key=lambda span: span.start)


def _standing_alone(checked: CheckedResume) -> Iterator[Fact]:
    """The facts that are what their lines say, and not a part of an entry."""
    yield from filter(None, (checked.full_name, checked.email, checked.phone))
    yield from checked.skills
    yield from checked.certifications
    yield from checked.languages
    yield from checked.achievements
    for job in checked.experience:
        for position in job.positions:
            yield from position.highlights


def _span(evidence: Evidence) -> Span:
    return Span(evidence.start, evidence.end, line_hyphens_kept=True)


def _says_something(line: str) -> bool:
    written = line.strip()
    if not any(map(str.isalnum, written)) or _PAGE_NUMBER.fullmatch(written):
        return False
    return not _opens_what_follows(line)


def _opens_what_follows(line: str) -> bool:
    written = line.strip()
    return heading_of(written) is not None or written.endswith(":")
