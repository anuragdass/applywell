"""What the lines a model gives for a job or a course show, and what they leave open.

Which lines an entry covers is the model's answer. Nothing here moves or widens them.
"""

from collections.abc import Collection, Hashable

from applywell.schemas.resume_answer import Education, Position
from applywell.schemas.resume_facts import Doubt, DropReason, FactPart
from applywell.services.resume_facts.dates import Periods, ReadDates, read_dates, written_periods
from applywell.services.resume_facts.proof import Proof
from applywell.services.resume_facts.text_index import Span

_AROUND_A_DATE = 1000

type Claim = Position | Education


class Entries:
    def __init__(self, proof: Proof, claims: Collection[Claim]) -> None:
        self.proof = proof
        self.claims = tuple(
            claim for claim in claims if proof.lines.span(claim.first_line, claim.last_line)
        )
        self._periods: dict[int, Periods] = {}

    def lines_are_shared(self, claim: Claim) -> bool:
        return any(
            other.first_line <= claim.last_line and claim.first_line <= other.last_line
            for other in self.claims
            if other != claim
        )

    def read_dates(
        self, pointed_at: str, spans: Collection[Span], *, lone_date_is_an_end: bool
    ) -> tuple[ReadDates, Span | None]:
        """Reads the line, among these spans, that holds the copied words, and says which span."""
        index = self.proof.index
        for span in spans:
            if pointed_at and (place := index.find_words(pointed_at, span)):
                line = index.lines(place)
                # A date is read from the words beside it, and a file may have no line breaks.
                start = max(line.start, place.start - _AROUND_A_DATE)
                within = (place.start - start, place.end - start)
                text = self.proof.public[start : min(line.end, place.end + _AROUND_A_DATE)]
                dates = read_dates(text, within, lone_date_is_an_end=lone_date_is_an_end)
                if dates.refusal or not dates.found:
                    self.proof.drop(FactPart.DATES, dates.refusal or DropReason.DATE_NOT_FOUND)
                return dates, span
        if pointed_at:
            self.proof.drop(FactPart.DATES, DropReason.DATE_NOT_FOUND)
        return ReadDates(), None

    def date_doubts(
        self, numbers: Collection[int], body: Collection[int], dates: ReadDates
    ) -> list[Doubt]:
        """A period counts on any line; a date on its own only outside the highlights."""
        ranges: set[tuple[Hashable, Hashable]] = set()
        lone: set[Hashable] = set()
        for number in numbers:
            periods = self._on_line(number)
            ranges |= periods.ranges
            if number not in body:
                lone |= periods.lone
        lone -= {end for period in ranges for end in period}
        doubts = [Doubt.SEVERAL_DATES] if len(ranges) + len(lone) > 1 else []
        if (ranges or lone) and not dates.found:
            doubts.append(Doubt.DATE_NOT_READ)
        return doubts

    def _on_line(self, number: int) -> Periods:
        if number not in self._periods:
            span = self.proof.lines.spans[number - 1]
            self._periods[number] = written_periods(self.proof.public[span.start : span.end])
        return self._periods[number]
