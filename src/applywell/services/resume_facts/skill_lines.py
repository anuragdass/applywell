"""Which lines of a resume list its owner's skills, and what of them no item covers."""

import re
from bisect import bisect_right
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from itertools import groupby
from typing import NamedTuple

from applywell.schemas.resume_answer import SkillList
from applywell.services.resume_facts.dates import is_only_dates
from applywell.services.resume_facts.headings import (
    Section,
    heading_of,
    is_skills_subheading,
    skills_on_the_line,
)
from applywell.services.resume_facts.private import is_split_private_detail, private_parts
from applywell.services.resume_facts.proof import Proof
from applywell.services.resume_facts.text_index import BULLETS, Areas, Span, TextIndex
from applywell.services.resume_facts.wording import list_places, split_list
from applywell.services.resume_text.cleaning import GAP

SEPARATORS = ",;|\u2022\u00b7\u060c\u3001"
_A_WRITTEN_CHARACTER = re.compile(r"[^\n]")
# A name at the start of a row, then a colon or a wide gap, then what it heads.
_ROW = re.compile(
    rf"[\s{re.escape(''.join(BULLETS))}]*+(?P<label>[^,;|:\uff1a\t]*[^,;|:\uff1a\t ]) *"
    r"(?P<parting>[:\uff1a](?!//|(?<=\d.)\d)[ \t]*|\t[ \t]*)"
)
# Words that are no skill in any trade. A general one says so only when joined to another of these.
_GROUP_WORD = (
    r"(?:(?:programming )?languages|tools|databases|frameworks|libraries|platforms|technologies)"
)
_GENERAL_WORD = rf"(?:{_GROUP_WORD}|equipment|software|utilities)"
_NAMES_A_GROUP = re.compile(
    rf"{_GROUP_WORD}|{_GENERAL_WORD} (?:&|and) {_GENERAL_WORD}", re.IGNORECASE
)


@dataclass(frozen=True)
class SkillLines:
    numbers: tuple[int, ...] = ()
    # What of the wanted lines is not sent: private and contact parts, and lines left empty.
    withheld: tuple[Span, ...] = ()
    # Headings of skills sections, which are not items.
    headings: tuple[Span, ...] = ()
    # Lines under a skills heading that name a group, such as "Languages".
    subheadings: frozenset[int] = frozenset()
    # Whether a heading or the answer says that skills stand somewhere.
    expected: bool = False
    # Lines of which a part is kept back.
    private: int = 0
    # Lines under a skills heading that the answer gives to a job or a course and not to skills.
    claimed: int = 0


@dataclass(frozen=True)
class RowLabel:
    place: Span
    # Whether its words show that it names the row's group and is not a skill.
    names_a_group: bool


class RowLabels:
    def __init__(self, labels: Sequence[RowLabel] = ()) -> None:
        self.labels = tuple(labels)

    def at(self, place: Span) -> RowLabel | None:
        """The label that a place stands in, of labels given in the order of the text."""
        index = bisect_right(self.labels, place.start, key=lambda label: label.place.start) - 1
        if index < 0 or not self.labels[index].place.contains(place):
            return None
        return self.labels[index]


class _Row(NamedTuple):
    place: Span
    label: str
    # Whether a wide gap parts the label from the rest, as between the cells of a table.
    cell: bool
    rest: str


class SkillLineFinder:
    def __init__(self, proof: Proof) -> None:
        self.proof = proof
        self.text = proof.index.text
        self.spans = proof.lines.spans
        self.lines = tuple(self.text[span.start : span.end].strip() for span in self.spans)

    def find(
        self,
        groups: Sequence[SkillList],
        *,
        entries: Collection[int],
        contacts: Sequence[Span],
        with_headed: bool,
    ) -> SkillLines:
        """The lines the answer points at, with every section under a skills heading.

        A line of a job or a course, among `entries`, goes only if the answer points at it, as
        in two columns that the file interleaves. `contacts` never go."""
        total = len(self.lines)
        pointed: set[int] = set()
        for group in groups:
            pointed.update(range(max(group.first_line, 1), min(group.last_line, total) + 1))
        headings, section, heading_only = (
            self._headed(pointed) if with_headed else ([], set(), set())
        )
        wanted = sorted(pointed | section | heading_only)
        reached: dict[int, list[Span]] = {}
        for contact in contacts:
            reached.setdefault(self._number(contact.start), []).append(contact)
        withheld = {n: self._private(n) for n in wanted}
        hidden = {n: [*reached.get(n, []), *withheld[n]] for n in wanted}
        left = [n for n in wanted if self._visible(n, hidden[n])]
        # A line that is only a way to reach the person was never a line of skills.
        private = sum(
            bool(withheld[n]) or self._is_blanked(n) or (n in reached and n in left) for n in wanted
        )
        for number in wanted:
            if not self._visible(number, hidden[number]):
                hidden[number] = [self.spans[number - 1]]
        unpointed = set(entries) - pointed
        return SkillLines(
            numbers=tuple(n for n in left if n not in unpointed and n not in heading_only),
            withheld=tuple(span for n in wanted for span in hidden[n]),
            headings=tuple(headings),
            subheadings=frozenset(n for n in section if is_skills_subheading(self.lines[n - 1])),
            expected=bool(headings or groups),
            private=private,
            claimed=sum(n in unpointed and n in section for n in left),
        )

    def text_of(self, lines: SkillLines) -> str:
        sent = self.sent(lines).text
        spans = (self.spans[number - 1] for number in lines.numbers)
        return "\n".join(self._tidy(sent[span.start : span.end]) for span in spans)

    def sent(self, lines: SkillLines) -> TextIndex:
        """The resume with all that is not sent blanked, so that every place stays where it is."""
        kept = list(_A_WRITTEN_CHARACTER.sub(" ", self.text))
        for number in lines.numbers:
            span = self.spans[number - 1]
            kept[span.start : span.end] = self.proof.public[span.start : span.end]
        for span in lines.withheld:
            kept[span.start : span.end] = " " * (span.end - span.start)
        return TextIndex("".join(kept), excluded=self.proof.index.excluded)

    def withheld(self, lines: SkillLines) -> TextIndex:
        kept = list(_A_WRITTEN_CHARACTER.sub(" ", self.text))
        for span in lines.withheld:
            kept[span.start : span.end] = self.text[span.start : span.end]
        return TextIndex("".join(kept), excluded=self.proof.index.excluded)

    def row_labels(self, lines: SkillLines, sent: TextIndex) -> RowLabels:
        """The names that head rows of a list.

        A colon at a line's end heads the lines under it. Rows parted by a colon, or by a wide
        gap, have labels if one of them goes on with a list. A skill can head a row too."""
        rows: list[_Row] = []
        for number in lines.numbers:
            span = self.spans[number - 1]
            headed = (head.end for head in lines.headings if span.contains(head))
            start = max(headed, default=span.start)
            if found := _ROW.match(sent.text, start, span.end):
                place = Span(*found.span("label"), line_hyphens_kept=True)
                # A spaced slash parts two names, as a comma does.
                rest = sent.text[found.end() : span.end].strip().replace(" / ", " | ")
                cell = GAP in found["parting"]
                if rest or (not cell and number + 1 in lines.numbers):
                    rows.append(_Row(place, found["label"], cell, rest))
        listing = {row.cell for row in rows if len(split_list(row.rest, SEPARATORS)) > 1}
        return RowLabels(
            [
                RowLabel(row.place, _NAMES_A_GROUP.fullmatch(row.label) is not None)
                for row in rows
                if not row.rest or row.cell in listing
            ]
        )

    def unread(self, lines: SkillLines, covered: Sequence[Span]) -> int:
        """The stretches between separators that no item of the answer stands in."""
        accounted = Areas((*covered, *lines.withheld, *lines.headings))
        runs = groupby(enumerate(lines.numbers), lambda pair: pair[1] - pair[0])
        numbered = ([number for _, number in run] for _, run in runs)
        return sum(
            not accounted.overlap(piece) and not self.proof.index.is_excluded(piece)
            for run in numbered
            if (block := self.proof.lines.run(run))
            for piece in self._pieces(block)
        )

    def _pieces(self, block: Span) -> list[Span]:
        """What may each be an item: not a group's name, a date or a mere sign."""
        written = self.text[block.start : block.end].split("\n")
        # In a table of groups, the first cell of a row is its label.
        table = any(self._labels_a_list(line.strip()) for line in written)
        pieces: list[Span] = []
        start = block.start
        for line in written:
            skipped = 0
            if table and GAP in line.strip():
                skipped = line.index(GAP, len(line) - len(line.lstrip())) + 1
            if not is_skills_subheading(line.strip()):
                # A spaced slash parts two names, as a comma does.
                parted = line[skipped:].replace(" / ", " | ")
                for first, last in list_places(parted, SEPARATORS + GAP):
                    words = line[skipped + first : skipped + last].rstrip()
                    name = words.rpartition(": ")[2].strip()
                    if name.endswith(":") or not any(map(str.isalnum, name)):
                        continue
                    if not is_only_dates(name):
                        end = start + skipped + first + len(words)
                        pieces.append(Span(end - len(name), end, True))
            start += len(line) + 1
        return pieces

    def _labels_a_list(self, line: str) -> bool:
        label, gap, rest = line.partition(GAP)
        return bool(gap) and len(split_list(label, SEPARATORS)) == 1 < len(
            split_list(rest, SEPARATORS)
        )

    def _headed(self, pointed: set[int]) -> tuple[list[Span], set[int], set[int]]:
        """The skills headings, the lines of the lists under them, and the lines that are a
        heading and nothing else."""
        headings: list[Span] = []
        section: set[int] = set()
        heading_only: set[int] = set()
        inside = False
        for number, line in enumerate(self.lines, 1):
            # Inside the answer's own range, "Leadership" is an item unless set as a heading.
            may_end = number not in pointed or line.isupper() or line.endswith(":")
            if inside and may_end and self._ends_a_section(line):
                inside = False
            lone = number in pointed and number + 1 not in pointed
            length = self._heading_length(line, inside=inside, lone=lone)
            if length is None:
                if inside:
                    section.add(number)
                continue
            begins = self.text.index(line, self.spans[number - 1].start)
            headings.append(Span(begins, begins + length, True))
            if length < len(line):
                section.add(number)
            elif not line.startswith(BULLETS):
                heading_only.add(number)
            inside = True
        return headings, section, heading_only

    def _heading_length(self, line: str, *, inside: bool, lone: bool) -> int | None:
        """How much of a line is a skills heading, if it has one."""
        if start := skills_on_the_line(line):
            return start
        cells = line.split(GAP)
        if heading_of(cells[0]) is not Section.SKILLS:
            return None
        # Under a skills heading, or pointed at alone, "Communication skills" is an item.
        if (inside or lone) and not line.endswith(":"):
            return None
        return len(line) if all(heading_of(cell) for cell in cells) else len(cells[0])

    def _ends_a_section(self, line: str) -> bool:
        """A marked line is an item, such as "Leadership", and a group's name opens no section."""
        if line.startswith(BULLETS) or is_skills_subheading(line):
            return False
        return heading_of(line) not in (None, Section.SKILLS)

    def _private(self, number: int) -> list[Span]:
        """The private parts of a line: all of it if it shares one with the line beside it."""
        span = self.spans[number - 1]
        if any(self._is_split_between(first) for first in (number - 1, number)):
            return [span]
        written = self.text[span.start : span.end]
        return [Span(span.start + a, span.start + b, True) for a, b in private_parts(written)]

    def _is_blanked(self, number: int) -> bool:
        """Whether a personal detail or a statement was taken out of the line."""
        span = self.spans[number - 1]
        written = self.text[span.start : span.end]
        return written != self._tidy(written) or written != self.proof.public[span.start : span.end]

    def _visible(self, number: int, hidden: list[Span]) -> str:
        span = self.spans[number - 1]
        kept = list(self.proof.public[span.start : span.end])
        for part in hidden:
            first, last = part.start - span.start, part.end - span.start
            kept[first:last] = " " * (last - first)
        return self._tidy("".join(kept))

    def _tidy(self, written: str) -> str:
        return GAP.join(" ".join(cell.split()) for cell in written.split(GAP)).strip()

    def _is_split_between(self, first: int) -> bool:
        if not 1 <= first < len(self.lines):
            return False
        return is_split_private_detail(self.lines[first - 1], self.lines[first])

    def _number(self, position: int) -> int:
        return bisect_right(self.spans, position, key=lambda span: span.start)
