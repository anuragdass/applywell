"""Keeps of each job what its own lines and its employer's line show."""

from itertools import groupby, pairwise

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
from applywell.services.comparable_text import comparison_key
from applywell.services.quoting.text_index import Span, wraps
from applywell.services.resume_facts.bullets import (
    BulletFinder,
    JobBullets,
    may_go_on,
    reads_as_a_heading,
    written_without_mark,
)
from applywell.services.resume_facts.dates import (
    ReadDates,
    is_only_dates,
    read_dates,
    writes_a_date,
)
from applywell.services.resume_facts.entries import Entries
from applywell.services.resume_facts.proof import Proof, unique
from applywell.services.resume_facts.wording import may_include_place
from applywell.services.resume_text.cleaning import GAP

# A job's title and employer, with its dates, open its entry.
_HEADING_LINES = 2

type _Found = tuple[str | None, int, Evidence, PositionFact]

# A shorter line in a job is as likely a place or a team as something done there.
_WORDS_OF_A_DUTY = 5

# A company's name and a job's title, each written for itself.
_PLACES_OF_TWO_NAMES = 2


class Experience:
    def __init__(self, proof: Proof, entries: Entries, claims: list[Position]) -> None:
        self.proof = proof
        self.entries = entries
        self.claims = claims
        self.bullets = BulletFinder(proof, entries.claims)
        self._highlights: dict[tuple[int, ...], Fact | None] = {}
        self._left_out: set[int] = set()
        self._noted: set[tuple[int, int, int, str]] = set()
        self._widths: dict[tuple[int, int], int] = {}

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
        set_apart = None if dates.found else self._dates_set_apart(claim, apart=apart)
        dates = set_apart or dates
        found = self.bullets.find(claim)
        listed, unsure = self._listed_lines(claim, found)
        highlighted = {number for lines in listed for number in lines}
        if employer and title and self._is_only_the_title(claim, employer, title, highlighted):
            self.proof.drop(FactPart.EMPLOYER, DropReason.ALREADY_ANOTHER_FACT)
            employer = None
        doubts = self.entries.date_doubts(numbers, highlighted, dates)
        doubts.extend(found.doubts)
        if unsure and Doubt.UNSURE_BULLET_END not in doubts:
            doubts.append(Doubt.UNSURE_BULLET_END)
        if set_apart:
            doubts.append(Doubt.DATES_NOT_AS_COPIED)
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
        highlights = [self._once(lines) for lines in listed]
        position = PositionFact(
            title=title,
            location=location,
            start=dates.start,
            end=dates.end,
            current=dates.current,
            evidence=self.proof.evidence(entry),
            highlights=unique(
                sorted(filter(None, highlights), key=lambda fact: fact.evidence.start),
                lambda fact: fact.evidence.start,
            ),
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

    def _is_only_the_title(
        self, claim: Position, employer: str, title: str, highlighted: set[int]
    ) -> bool:
        """Whether the words are written once, outside what was done in the job, and no other
        title stands under the same employer."""
        name = comparison_key(employer)
        if name != comparison_key(title):
            return False
        if any(
            other.employer_line == claim.employer_line
            and comparison_key(other.employer) == name
            and comparison_key(other.title) != name
            for other in self.claims
        ):
            return False
        numbers = {*range(claim.first_line, claim.last_line + 1), claim.employer_line}
        places = 0
        for span in self._runs(sorted(numbers - highlighted)):
            places += len(self.proof.index.all_words(employer, span))
            if places >= _PLACES_OF_TWO_NAMES:
                return False
        return True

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

    def count_unattached_bullets(self) -> None:
        unattached = {
            number
            for claim in self.claims
            if self.proof.lines.span(claim.first_line, claim.last_line)
            for number in self.bullets.find(claim).unattached
            # They are counted as achievements, not as points of a job.
            if not self.proof.is_among_achievements(number)
        }
        for _ in unattached | self._left_out:
            self.proof.drop(FactPart.HIGHLIGHT, DropReason.UNATTACHED)

    def _dates_set_apart(self, claim: Position, *, apart: bool) -> ReadDates | None:
        """One whole period set to the side of the lines that open the entry."""
        found: list[ReadDates] = []
        last = min(claim.first_line + _HEADING_LINES - 1, claim.last_line)
        for number in range(claim.first_line, last + 1):
            span = self.proof.lines.spans[number - 1]
            _, gap, cell = self.proof.public[span.start : span.end].rpartition(GAP)
            if not gap or (apart and number == claim.employer_line) or not is_only_dates(cell):
                continue
            dates = read_dates(cell, None, lone_date_is_an_end=False)
            if not dates.refusal and dates.start and (dates.end or dates.current):
                found.append(dates)
        return found[0] if len(found) == 1 else None

    def _listed_lines(self, claim: Position, found: JobBullets) -> tuple[list[list[int]], bool]:
        """The lines of each highlight, what the text marks, else what the model lists, and
        whether the text leaves open where one of them ends."""
        marked = [list(range(bullet.first, bullet.last + 1)) for bullet in found.bullets]
        # Only a job's own marks say that its bullets are its duties; others may still be listed.
        listed_marks = marked if found.marked else []
        covered = {number for lines in listed_marks for number in lines}
        stated: list[list[int]] = []
        unsure = refused = False
        for lines in claim.highlights:
            if found.marked and lines and covered.issuperset(lines):
                continue
            if not all(claim.first_line <= number <= claim.last_line for number in lines):
                self.proof.drop(FactPart.HIGHLIGHT, DropReason.WRONG_PLACE)
                refused = True
                continue
            if found.marked and not (
                covered.isdisjoint(lines) and self._reads_as_a_duty(claim, lines)
            ):
                self.proof.drop(FactPart.HIGHLIGHT, DropReason.WRONG_KIND)
                continue
            refused = refused or self.proof.lines.run(lines) is None
            unsure = unsure or not all(self._runs_on(a, b) for a, b in pairwise(lines))
            if stated and lines and self._runs_on(stated[-1][-1], lines[0]):
                stated[-1] = [*stated[-1], *lines]
            else:
                stated.append(lines)
        listed = [*stated, *marked]
        cut = self._cut_short(claim, stated, listed)
        # A highlight that is refused is already counted, and likely stood for these lines.
        if not (refused or found.marked):
            self._left_out.update(cut)
            self._note_left_out(claim, listed)
        parted = any(self._may_run_on(claim, a[-1], b[0]) for a, b in pairwise(stated))
        return listed, unsure or parted or bool(cut)

    def _reads_as_a_duty(self, claim: Position, numbers: list[int]) -> bool:
        """Whether the lines are no heading, employer, title or date line of the job."""
        if not numbers or any(
            self.proof.sections[number - 1]
            or number == claim.employer_line
            or is_only_dates(self.bullets.lines[number - 1])
            or (number < claim.first_line + _HEADING_LINES and self._states(claim, number))
            for number in numbers
        ):
            return False
        # The name of a project is a heading that no list of headings knows.
        written = " ".join(self.bullets.lines[number - 1] for number in numbers)
        return len(written.split()) > 1 and not reads_as_a_heading(written)

    def _states(self, claim: Position, number: int) -> bool:
        span = self.proof.lines.spans[number - 1]
        stated = filter(None, (claim.title, claim.location, claim.dates))
        return any(self.proof.index.find_words(value, span) for value in stated)

    def _runs_on(self, number: int, following: int) -> bool:
        lines = self.bullets.lines
        return following == number + 1 and wraps(lines[number - 1], lines[following - 1])

    def _may_run_on(self, claim: Position, number: int, following: int) -> bool:
        if following != number + 1:
            return False
        lines = self.bullets.lines
        return self._runs_on(number, following) or may_go_on(
            lines[number - 1], lines[following - 1], self._width(claim)
        )

    def _width(self, claim: Position) -> int:
        """The longest line of the job."""
        span = (claim.first_line, claim.last_line)
        if span not in self._widths:
            lines = self.bullets.lines[claim.first_line - 1 : claim.last_line]
            self._widths[span] = max(map(len, lines))
        return self._widths[span]

    def _cut_short(
        self, claim: Position, stated: list[list[int]], listed: list[list[int]]
    ) -> set[int]:
        """Lines, however short, that a stated highlight may run on to and that none holds."""
        covered = {number for lines in listed for number in lines}
        return {
            following
            for lines in stated
            if lines
            and (following := lines[-1] + 1) <= claim.last_line
            and following not in covered
            and following != claim.employer_line
            and not self.bullets.is_marked(following)
            and self.bullets.lines[following - 1]
            and not self.proof.sections[following - 1]
            and self._may_run_on(claim, lines[-1], following)
        }

    def _note_left_out(self, claim: Position, listed: list[list[int]]) -> None:
        """Lines of an unmarked job that read as duties and that no highlight holds."""
        key = claim.first_line, claim.last_line, claim.employer_line, claim.title
        if key in self._noted:
            return
        self._noted.add(key)
        covered = {number for lines in listed for number in lines}
        stated = tuple(filter(None, (claim.title, claim.location, claim.dates)))
        for number in range(claim.first_line, claim.last_line + 1):
            line = self.bullets.lines[number - 1]
            if number > claim.first_line and self.proof.sections[number - 1]:
                if not self.bullets.is_followed_by_a_job(claim):
                    return
                continue
            span = self.proof.lines.spans[number - 1]
            if (
                number not in covered
                and number != claim.employer_line
                and len(line.split()) >= _WORDS_OF_A_DUTY
                and not any(self.proof.index.find_words(value, span) for value in stated)
            ):
                self._left_out.add(number)

    def _once(self, numbers: list[int]) -> Fact | None:
        """Claims can share lines, and each highlight is checked and counted once."""
        key = tuple(numbers)
        if key not in self._highlights:
            self._highlights[key] = self._highlight(numbers)
        return self._highlights[key]

    def _highlight(self, numbers: list[int]) -> Fact | None:
        span = self.proof.lines.run(numbers)
        if (
            not span
            or span.end - span.start > EVIDENCE_MAX_LENGTH
            or self.proof.index.is_excluded(span)
        ):
            self.proof.drop(FactPart.HIGHLIGHT, DropReason.WRONG_PLACE)
            return None
        value = written_without_mark(self.proof.index.written(span))
        if value and self.proof.states_private_matter(span, value):
            self.proof.drop(FactPart.HIGHLIGHT, DropReason.PRIVATE_DETAIL)
            return None
        return Fact(value=value, evidence=self.proof.evidence(span)) if value else None
