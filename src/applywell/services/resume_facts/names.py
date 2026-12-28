"""Keeps of the skills, certifications and languages those that the resume writes."""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from itertools import islice, pairwise

from applywell.schemas.resume_answer import ItemKind, NamedList, ResumeItem
from applywell.schemas.resume_facts import Doubt, DoubtedFact, DropReason, Fact, FactPart
from applywell.services.comparable_text import comparison_key
from applywell.services.listed_names import split_list
from applywell.services.quoting.text_index import (
    Areas,
    Span,
    TextIndex,
    ends_unfinished,
    no_room_for_the_next_word,
    opens_a_remark,
)
from applywell.services.resume_facts.dates import is_only_dates
from applywell.services.resume_facts.proof import Proof, unique
from applywell.services.resume_facts.skill_lines import SEPARATORS, RowLabels
from applywell.services.resume_facts.wording import (
    names_a_school,
    without_enclosing_brackets,
)
from applywell.services.resume_text.cleaning import GAP

# A certification's own name may hold a comma.
_SEPARATORS = {
    FactPart.SKILL: SEPARATORS,
    FactPart.LANGUAGE: SEPARATORS,
    FactPart.CERTIFICATION: ";|\u2022\u00b7",
}
_PARTS: dict[ItemKind, FactPart] = {
    "skill": FactPart.SKILL,
    "spoken_language": FactPart.LANGUAGE,
    "certification": FactPart.CERTIFICATION,
    # Counted with the skills, which the lines were read for.
    "other": FactPart.SKILL,
}
# What opens a line of its own: a group's label, or a table's first cell.
_LABELLED = re.compile(r"[^,;|:\t]{1,40}[:\t]")
# A shorter block of lines shows nothing about where its column wraps.
_NARROWEST_FULL_BLOCK = 18
_AFTER_A_NAME = " :\uff1a"
# A name found this often and never usable is not looked for further.
_MOST_REFUSED = 50


@dataclass(frozen=True)
class ProvenItems:
    skills: tuple[DoubtedFact, ...] = ()
    # Certifications and languages.
    facts: dict[FactPart, tuple[Fact, ...]] = field(default_factory=dict)
    # Where the answer's items stand, whatever became of them.
    places: tuple[Span, ...] = ()
    # What each item was called, by its comparison key.
    kinds: dict[str, set[ItemKind]] = field(default_factory=dict)


@dataclass(frozen=True)
class _Found:
    kind: ItemKind
    place: Span
    # Whether the place took in a bracket from the next line.
    widened: bool


class NameChecker:
    def __init__(self, proof: Proof, taken: frozenset[str]) -> None:
        self.proof = proof
        self.taken = taken

    def check(self, part: FactPart, groups: Sequence[NamedList]) -> tuple[Fact, ...]:
        """The names of the first answer, each on the lines it gives."""
        facts: list[Fact] = []
        index = self.proof.index
        for group in groups:
            lines = self.proof.lines
            spans = [span for number in group.lines if (span := lines.span(number, number))]
            if together := lines.run(group.lines):
                spans.append(together)
            width = max(
                (
                    len(line.strip())
                    for s in spans
                    for line in index.text[s.start : s.end].split("\n")
                ),
                default=0,
            )
            for claimed in group.names:
                for piece in split_list(claimed, _SEPARATORS[part]):
                    name = piece.rstrip(_AFTER_A_NAME)
                    places = (
                        place for span in spans for place in self._within(index, name, span, width)
                    )
                    if place := next(places, None):
                        self._add(facts, part, self._fact(part, place, index))
                    else:
                        self.proof.drop(part, DropReason.VALUE_NOT_ON_LINES)
        return unique(facts, lambda fact: comparison_key(fact.value))

    def prove(
        self,
        items: Sequence[ResumeItem],
        sent: TextIndex,
        *,
        withheld: TextIndex,
        headings: Sequence[Span],
        labels: RowLabels,
    ) -> ProvenItems:
        """The items of the second answer, each as whole words of the text that was sent."""
        headed = Areas(headings)
        found: list[_Found] = []
        for item in items:
            part = _PARTS[item.kind]
            for name in self._names_in(part, item.text):
                place, reason = self._sent_place(name, sent, headed, labels)
                if place is None:
                    self.proof.drop(
                        part,
                        DropReason.PRIVATE_DETAIL
                        if reason is DropReason.VALUE_NOT_ON_LINES
                        and next(withheld.whole_words(name), None)
                        else reason,
                    )
                    continue
                taken_in = self._with_its_bracket(place, sent)
                found.append(_Found(item.kind, taken_in, taken_in != place))
        widened = [match.place for match in found if match.widened]
        skills: list[DoubtedFact] = []
        facts: dict[FactPart, list[Fact]] = {FactPart.CERTIFICATION: [], FactPart.LANGUAGE: []}
        kinds: dict[str, set[ItemKind]] = {}
        for match in found:
            place, part = match.place, _PARTS[match.kind]
            # "(SSE)" on a line of its own is part of the item before it, not one more.
            if any(wider != place and wider.contains(place) for wider in widened):
                continue
            key = comparison_key(sent.written(place))
            kinds.setdefault(key, set()).add(match.kind)
            label = labels.at(place)
            # Only the whole label: a part of one may well be a skill.
            a_group = label and label.names_a_group and place.contains(label.place)
            if match.kind == "other" or (match.kind == "skill" and a_group):
                self.proof.drop(part, DropReason.WRONG_KIND)
            elif GAP in sent.text[place.start : place.end]:
                self.proof.drop(part, DropReason.MORE_THAN_ONE_FACT)
            elif part is not FactPart.SKILL:
                self._add(facts[part], part, self._fact(part, place, sent))
            elif isinstance(fact := self._fact(part, place, sent), Fact):
                doubts = (Doubt.MAY_BE_A_LABEL,) if label else ()
                skills.append(DoubtedFact(value=fact.value, evidence=fact.evidence, doubts=doubts))
            else:
                self.proof.drop(part, fact)
        return ProvenItems(
            skills=unique(skills, lambda fact: comparison_key(fact.value)),
            facts={
                part: unique(listed, lambda fact: comparison_key(fact.value))
                for part, listed in facts.items()
            },
            places=tuple(match.place for match in found),
            kinds=kinds,
        )

    def _sent_place(
        self, name: str, sent: TextIndex, headed: Areas, labels: RowLabels
    ) -> tuple[Span | None, DropReason]:
        """Where the name stands, as a row's label only if nowhere else, or else why it cannot
        be taken."""
        reason = DropReason.VALUE_NOT_ON_LINES
        as_label: Span | None = None
        for place in islice(sent.whole_words(name), _MOST_REFUSED):
            if headed.overlap(place):
                reason = DropReason.WRONG_KIND
            elif self._reads_as_one(sent, place, sent.block_width(place.start)):
                if not labels.at(place):
                    return place, reason
                as_label = as_label or place
        return as_label, reason

    def _within(self, index: TextIndex, name: str, span: Span, width: int) -> Iterator[Span]:
        return (
            place
            for place in index.occurrences(name, span)
            if index.is_whole(place) and self._reads_as_one(index, place, width)
        )

    def _reads_as_one(self, index: TextIndex, place: Span, width: int) -> bool:
        """A name goes on over a line end from a line that is full for the block of lines around
        it, or unfinished, and never into a line that starts with a label."""
        lines = index.text[index.lines(place).start : index.lines(place).end].split("\n")
        opened = 0
        for line, following in pairwise(lines):
            opened += line.count("(") - line.count(")")
            rest = following.lstrip()
            if not rest or _LABELLED.match(rest):
                return False
            if not (
                opened > 0
                or ends_unfinished(line)
                or opens_a_remark(rest)
                or (
                    width >= _NARROWEST_FULL_BLOCK
                    and no_room_for_the_next_word(line.strip(), rest, width)
                )
            ):
                return False
        return True

    def _with_its_bracket(self, place: Span, sent: TextIndex) -> Span:
        """Also the bracketed remark that the wrapping of a line put on the next one."""
        text = sent.text
        if (end := text.find("\n", place.end)) < 0 or text[place.end : end].strip():
            return place
        stop = text.find("\n", end + 1)
        following = text[end + 1 : len(text) if stop < 0 else stop]
        remark = following.lstrip()
        closing = remark.find(")")
        if not opens_a_remark(remark) or closing < 0:
            return place
        start = end + 1 + len(following) - len(remark)
        return Span(place.start, start + closing + 1, place.line_hyphens_kept)

    def _add(self, facts: list[Fact], part: FactPart, found: Fact | DropReason) -> None:
        if isinstance(found, Fact):
            facts.append(found)
        else:
            self.proof.drop(part, found)

    def _names_in(self, part: FactPart, listed: str) -> Iterator[str]:
        """In "Timber: oak, ash" the word before the colon is looked at apart from its list."""
        for piece in split_list(listed, _SEPARATORS[part]):
            name = piece.rstrip(_AFTER_A_NAME)
            label, colon, rest = name.partition(": ")
            if part is FactPart.SKILL and colon and rest.strip() and self._heads_a_list(part, name):
                yield from (label.strip(), rest.strip())
            else:
                yield name

    def _heads_a_list(self, part: FactPart, name: str) -> bool:
        index = self.proof.index
        whole = Span(0, len(index.text), line_hyphens_kept=True)
        following = (
            index.text[place.start : index.lines(place).end].partition(":")[2]
            for place in index.all_words(name, whole)
        )
        return any(len(split_list(names, _SEPARATORS[part])) > 1 for names in following)

    def _fact(self, part: FactPart, place: Span, index: TextIndex) -> Fact | DropReason:
        written = index.written(place)
        if index.is_excluded(place) or not any(map(str.isalnum, written)):
            return DropReason.WRONG_PLACE
        if self.proof.states_private_matter(place, written):
            return DropReason.PRIVATE_DETAIL
        written = without_enclosing_brackets(written)
        if comparison_key(written) in self.taken:
            return DropReason.ALREADY_ANOTHER_FACT
        if is_only_dates(written) or (part is FactPart.CERTIFICATION and names_a_school(written)):
            return DropReason.WRONG_KIND
        if "@" in written or "://" in written:
            return DropReason.WRONG_KIND
        return Fact(value=written, evidence=self.proof.evidence(index.lines(place)))
