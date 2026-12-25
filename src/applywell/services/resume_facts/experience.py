"""Keeps of each job what its own lines and its employer's line show."""

from itertools import groupby

from applywell.schemas.profile import EVIDENCE_MAX_LENGTH
from applywell.schemas.resume_answer import Position
from applywell.schemas.resume_facts import (
    Doubt,
    DropReason,
    EmploymentFact,
    Evidence,
    Fact,
    FactPart,
    PositionFact,
)
from applywell.services.resume_facts.dates import writes_a_date
from applywell.services.resume_facts.entries import Entries
from applywell.services.resume_facts.proof import Proof, unique
from applywell.services.resume_facts.text_index import BULLETS, Span, comparison_key
from applywell.services.resume_facts.wording import may_include_place

type _Found = tuple[str | None, int, Evidence, PositionFact]


class Experience:
    def __init__(self, proof: Proof, entries: Entries, claims: list[Position]) -> None:
        self.proof = proof
        self.entries = entries
        self.claims = claims

    def check(self) -> tuple[EmploymentFact, ...]:
        found = [fact for claim in self.claims if (fact := self._position(claim))]
        jobs: list[EmploymentFact] = []
        # Titles that follow each other under one employer's line are one employment.
        for _, group in groupby(found, key=lambda item: item[:2]):
            members = list(group)
            employer, _, evidence, _ = members[0]
            jobs.append(
                EmploymentFact(
                    employer=employer,
                    employer_may_include_place=employer is not None and may_include_place(employer),
                    evidence=evidence,
                    positions=unique(
                        (position for *_, position in members),
                        lambda position: position.model_dump_json(exclude={"evidence"}),
                    ),
                )
            )
        return tuple(jobs)

    def _position(self, claim: Position) -> _Found | None:
        entry = self.proof.lines.span(claim.first_line, claim.last_line)
        if not entry or not self.proof.index.text[entry.start : entry.end].strip():
            self.proof.drop(FactPart.POSITION, DropReason.WRONG_PLACE)
            return None
        heading = self._heading(claim)
        named_on = self._employer_lines(claim, heading) if heading else None
        employer = (
            self.proof.value(FactPart.EMPLOYER, claim.employer, named_on) if named_on else None
        )
        title = self._title(claim.title, entry)
        if not (title or employer):
            return None
        apart = heading is not None and self._is_apart(claim, heading)
        numbers = [
            number
            for number in range(claim.first_line, claim.last_line + 1)
            if not (apart and number == claim.employer_line)
        ]
        own = self._runs(numbers)
        spans = [*own, heading] if apart and heading else own
        dates, read_from = self.entries.read_dates(claim.dates, spans, lone_date_is_an_end=False)
        highlighted = {number for lines in claim.highlights for number in lines}
        doubts = self.entries.date_doubts(numbers, highlighted, dates)
        if apart and dates.found and read_from == heading:
            doubts.append(Doubt.DATES_FROM_EMPLOYER_LINE)
        if self.entries.lines_are_shared(claim):
            doubts.append(Doubt.LINES_SHARED)
        if employer and self._another_employer_between(claim):
            doubts.append(Doubt.ANOTHER_EMPLOYER_BETWEEN)
        location = self._location(claim.location, entry, heading)
        written = ((employer, heading), (title, entry), (location, entry))
        if any(self._is_broken(value, span, heading) for value, span in written if span):
            doubts.append(Doubt.VALUE_ACROSS_LINES)
        highlights = (self._highlight(lines, entry) for lines in claim.highlights)
        position = PositionFact(
            title=title,
            location=location,
            start=dates.start,
            end=dates.end,
            current=dates.current,
            evidence=self.proof.evidence(entry),
            highlights=unique(filter(None, highlights), lambda fact: fact.evidence.start),
            doubts=tuple(doubts),
        )
        source = heading if employer and heading else entry
        key = claim.employer_line if employer else claim.first_line
        return employer, key, self.proof.evidence(source), position

    def _heading(self, claim: Position) -> Span | None:
        """The employer's line, which is inside the entry or above it, never below."""
        line = claim.employer_line
        heading = None if line > claim.last_line else self.proof.lines.span(line, line)
        if claim.employer and not heading:
            self.proof.drop(FactPart.EMPLOYER, DropReason.WRONG_PLACE)
        return heading

    def _employer_lines(self, claim: Position, heading: Span) -> Span:
        """A long name can run on to the next line of the entry."""
        last = min(claim.employer_line + 1, claim.last_line)
        return self.proof.lines.span(claim.employer_line, last) or heading

    def _is_broken(self, value: str | None, span: Span, heading: Span | None) -> bool:
        index = self.proof.index
        return value is not None and not any(
            index.find_words(value, place) for place in (span, heading) if place
        )

    def _title(self, value: str, entry: Span) -> str | None:
        title = self.proof.value(FactPart.TITLE, value, entry)
        if title and writes_a_date(title):
            self.proof.drop(FactPart.TITLE, DropReason.MORE_THAN_ONE_FACT)
            return None
        return title

    def _location(self, value: str, entry: Span, heading: Span | None) -> str | None:
        """A job's place may be written once, beside the employer."""
        index = self.proof.index
        if (
            heading
            and value
            and not index.find_words(value, entry)
            and index.find_words(value, heading)
        ):
            return self.proof.value(FactPart.JOB_LOCATION, value, heading)
        return self.proof.value(FactPart.JOB_LOCATION, value, entry)

    def _runs(self, numbers: list[int]) -> list[Span]:
        """The given lines as unbroken stretches of text."""
        runs = (
            list(group) for _, group in groupby(enumerate(numbers), lambda pair: pair[1] - pair[0])
        )
        return [span for run in runs if (span := self.proof.lines.span(run[0][1], run[-1][1]))]

    def _is_apart(self, claim: Position, heading: Span) -> bool:
        """A heading above the entry is not its own, nor is one that several titles share,
        unless this title is written on it."""
        if claim.employer_line < claim.first_line:
            return True
        shared = any(
            other.employer_line == claim.employer_line for other in self.claims if other != claim
        )
        return shared and not self.proof.index.find_words(claim.title, heading)

    def _another_employer_between(self, claim: Position) -> bool:
        name = comparison_key(claim.employer)
        return any(
            claim.employer_line < other.employer_line <= claim.last_line
            and other.employer
            and comparison_key(other.employer) != name
            for other in self.claims
        )

    def _highlight(self, numbers: list[int], entry: Span) -> Fact | None:
        span = self.proof.lines.run(numbers)
        if (
            not span
            or span.end - span.start > EVIDENCE_MAX_LENGTH
            or not entry.contains(span)
            or self.proof.index.is_excluded(span)
        ):
            self.proof.drop(FactPart.HIGHLIGHT, DropReason.WRONG_PLACE)
            return None
        value = self.proof.index.written(span).lstrip("".join(BULLETS) + " ")
        if value and self.proof.states_private_matter(span, value):
            self.proof.drop(FactPart.HIGHLIGHT, DropReason.PRIVATE_DETAIL)
            return None
        return Fact(value=value, evidence=self.proof.evidence(span)) if value else None
