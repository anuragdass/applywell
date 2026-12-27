"""Keeps of a model's answer what the posting proves, never more strictly than the posting."""

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from functools import cached_property
from itertools import pairwise

from applywell.schemas.posting_answer import AskedItem, AskedName, PostingAnswer
from applywell.schemas.requirements import (
    REQUIREMENT_EVIDENCE_LENGTH,
    Alternative,
    DroppedRequirement,
    DropReason,
    PostingRequirements,
    Requirement,
    Strength,
)
from applywell.services.comparable_text import comparison_key
from applywell.services.posting_requirements.alternatives import (
    Name,
    are_bare_choices,
    grouped,
    shows_more_choices,
    under_a_shared_head,
    under_a_shared_tail,
)
from applywell.services.posting_requirements.names import (
    is_a_fact_of_the_job,
    is_general_word,
    is_no_thing,
    is_vague,
    trimmed,
)
from applywell.services.posting_requirements.replaced_lengths import is_one_way_of_several
from applywell.services.posting_requirements.sections import Section, label_of, opens_a_part
from applywell.services.posting_requirements.wording import asks, sentences_of, weakened
from applywell.services.posting_requirements.wrapping import unwrapped
from applywell.services.posting_requirements.years import (
    applicants_length,
    is_tied,
    length_in,
    names_no_subject,
)
from applywell.services.quoting.numbering import Lines
from applywell.services.quoting.text_index import Span, TextIndex

_NAME_LENGTH = 80
# A real answer misses a few names; looking up each of thousands would take minutes.
_MOST_SHARED = 30
_MOST_LINES = 15
_FEWEST_ASKING_LINES = 5
# Fewer than one asking line in this many.
_SMALLEST_SHARE_READ = 4
_STRONGEST_FIRST: tuple[Strength, ...] = ("must", "nice", "unclear", "used")


@dataclass(frozen=True)
class Posting:
    """The posting's text, the part each line stands in, and the lines the model was shown."""

    text: str
    sections: Sequence[Section]
    sent: frozenset[int]
    partly_read: bool
    instructions_found: bool

    @property
    def title(self) -> str:
        return self.text.partition("\n")[0]

    @cached_property
    def proof(self) -> str:
        """What names are proven in: the same positions, with wrapped sentences on one line."""
        return unwrapped(self.text)

    @cached_property
    def index(self) -> TextIndex:
        return TextIndex(self.proof)

    @cached_property
    def lines(self) -> Lines:
        return Lines(TextIndex(self.text).all_lines())


class RequirementCheck:
    def __init__(self, posting: Posting) -> None:
        self.posting = posting
        self.dropped: list[DroppedRequirement] = []
        self.read_at: list[int] = []
        self.general: list[Requirement] = []
        # Items that lost a name, which may have been an alternative.
        self.lost: set[int] = set()
        self._ends: dict[int, list[tuple[int, int]]] = {}

    def check(self, answer: PostingAnswer) -> PostingRequirements:
        items = answer.requirements
        names = self._proven(items)
        found = [
            requirement
            for group in grouped(self.posting.proof, names)
            if (requirement := self._requirement(items, group))
        ]
        return PostingRequirements(
            requirements=_without_repeats((*found, *self.general)),
            dropped=tuple(self.dropped),
            instructions_found=self.posting.instructions_found,
            partly_read=self.posting.partly_read,
        )

    def has_read_too_little(self, result: PostingRequirements) -> bool:
        """Nothing at all, or next to nothing of the lines that plainly ask for something."""
        asking = {
            self._logical(self.posting.lines.spans[number - 1].start)[1]
            for number in self.posting.sent
            if self._asks(number)
        }
        read = {self._logical(position)[1] for position in self.read_at}
        few_read = len(asking) >= _FEWEST_ASKING_LINES and (
            len(asking & read) * _SMALLEST_SHARE_READ < len(asking)
        )
        return not result.requirements or few_read

    def _asks(self, number: int) -> bool:
        span = self.posting.lines.spans[number - 1]
        line = self.posting.text[span.start : span.end]
        listed = self.posting.sections[number - 1] in ("must", "nice")
        return not opens_a_part(line) and (listed or asks(line))

    def _drop(self, item: AskedItem, reason: DropReason, evidence: str | None = None) -> None:
        self.dropped.append(DroppedRequirement(kind=item.kind, reason=reason, evidence=evidence))

    def _proven(self, items: Sequence[AskedItem]) -> list[Name]:
        """In the order of the text; of two names on the same words, the longer."""
        found: list[Name] = []
        missing: list[tuple[int, AskedName, Span]] = []
        for number, item in enumerate(items):
            span = self._paragraphs_named(item)
            named = [one for one in item.any_of if one.name and not names_no_subject(one.name)]
            if not span:
                self._drop(item, "wrong_lines" if named else "no_name")
            elif not named:
                self._read_experience_in_general(item, span)
            else:
                # A length of nothing named, offered beside a name, cannot be said.
                if len(named) < len(item.any_of):
                    self.lost.add(number)
                found.extend(self._names_of(items, number, span, named, missing))
        # Only a name on the same lines can lend its words.
        places = {(name.start, name.end): name for name in found}.values()
        for count, (number, asked, span) in enumerate(missing):
            item = items[number]
            near = [name for name in places if span.start <= name.start < span.end]
            if count < _MOST_SHARED and (shared := self._shared(asked.name, near)):
                found.append(Name(*shared, number, item.strength, asked.years))
            else:
                self.lost.add(number)
                line = self.posting.proof[span.start : span.end].strip()
                self._drop(item, "not_on_lines", line[:REQUIREMENT_EVIDENCE_LENGTH] or None)
        kept: list[Name] = []
        for name in sorted(found, key=lambda name: (name.start, -name.end)):
            if not kept or name.start >= kept[-1].end:
                kept.append(name)
        general = {
            name
            for name, after in pairwise(kept)
            if is_general_word(self.posting.proof, name.end, after.start)
        }
        return [name for name in kept if name not in general]

    def _shared(self, written: str, near: Sequence[Name]) -> tuple[int, int] | None:
        """A name the posting writes only in part, sharing its first or last words with another."""
        for shared in (under_a_shared_head, under_a_shared_tail):
            places = (shared(self.posting.proof, written, name) for name in near)
            if place := next(filter(None, places), None):
                return place
        return None

    def _names_of(
        self,
        items: Sequence[AskedItem],
        number: int,
        span: Span,
        named: Sequence[AskedName],
        missing: list[tuple[int, AskedName, Span]],
    ) -> Iterator[Name]:
        """The names found on its lines; the others are left in `missing`."""
        item = items[number]
        for asked in named:
            if len(asked.name) > _NAME_LENGTH:
                self.lost.add(number)
                self._drop(item, "name_too_long")
                continue
            place = self.posting.index.find_words(asked.name, span)
            if not place or self._line_of(place.start) not in self.posting.sent:
                missing.append((number, asked, span))
                continue
            start, end = trimmed(self.posting.proof, place.start, place.end)
            written = self.posting.proof[start:end]
            if not written or is_vague(written) or is_no_thing(written, self.posting.title):
                self.lost.add(number)
                self._drop(item, "not_a_thing")
            else:
                yield Name(start, end, number, item.strength, asked.years)

    def _paragraphs_named(self, item: AskedItem) -> Span | None:
        """The lines it names, whole where a sentence wraps beyond them."""
        first, last = min(item.lines, default=0), max(item.lines, default=0)
        named = self.posting.lines.span(first, last)
        if not named or last - first > _MOST_LINES:
            return None
        _, start = self._logical(named.start)
        line, line_start = self._logical(max(named.end - 1, named.start))
        return Span(start, max(line_start + len(line), named.end), line_hyphens_kept=True)

    def _read_experience_in_general(self, item: AskedItem, span: Span) -> None:
        """ "Experience: 2 to 4 years": no subject is named, and none is made up."""
        lengths = (one.years or length_in(one.name) for one in item.any_of)
        claimed = next(filter(None, lengths), None)
        position = span.start
        while claimed and item.kind in ("skill", "experience") and position < span.end:
            line, start = self._logical(position)
            listed = self._section(start) in ("must", "nice")
            for first, last in self._sentences(start, line):
                sentence = line[first:last]
                if self._line_of(start + first) in self.posting.sent and (
                    found := applicants_length(sentence, claimed, listed=listed)
                ):
                    self.read_at.append(start + first)
                    place = len(sentence) - len(sentence.lstrip())
                    self.general.append(
                        Requirement(
                            kind="experience",
                            strength=self._unless_replaced(
                                self._strength(
                                    item.strength, start, sentence, place, len(sentence)
                                ),
                                [(start + first + found[0], start + first + found[1])],
                            ),
                            any_of=(Alternative(name=None, years=claimed),),
                            others_accepted=False,
                            evidence=sentence.strip()[:REQUIREMENT_EVIDENCE_LENGTH],
                        )
                    )
                    return
            position = start + len(line) + 1
        self._drop(item, "no_name")

    def _line_of(self, position: int) -> int:
        return self.posting.text.count("\n", 0, position) + 1

    def _logical(self, position: int) -> tuple[str, int]:
        """The line, or the wrapped sentences, around a position, and where that starts."""
        proof = self.posting.proof
        start = proof.rfind("\n", 0, position) + 1
        end = proof.find("\n", position)
        return proof[start : len(proof) if end < 0 else end], start

    def _sentences(self, line_start: int, line: str) -> list[tuple[int, int]]:
        if line_start not in self._ends:
            self._ends[line_start] = sentences_of(line)
        return self._ends[line_start]

    def _sentence(self, name: Name) -> tuple[str, int, int]:
        """The sentence around a name, and where in it the name stands."""
        line, line_start = self._logical(name.start)
        start, end = name.start - line_start, name.end - line_start
        sentences = self._sentences(line_start, line)
        first = max((first for first, _ in sentences if first <= start), default=0)
        last = next((last for _, last in sentences if last >= end), len(line))
        return line[first:last], start - first, end - first

    def _section(self, position: int) -> Section:
        line = self._logical(position)[0]
        return label_of(line) or self.posting.sections[self._line_of(position) - 1]

    def _strength(
        self, claimed: Strength, position: int, sentence: str, start: int, end: int
    ) -> Strength:
        return weakened(claimed, sentence, start, end, self._section(position))

    def _unless_replaced(self, strength: Strength, places: Sequence[tuple[int, int]]) -> Strength:
        """What some applicants may replace is no "must" for all of them."""
        if strength != "must":
            return strength
        line, line_start = self._logical(places[0][0])
        on_line = [(start - line_start, end - line_start) for start, end in places]
        return "unclear" if is_one_way_of_several(line, on_line) else strength

    def _requirement(self, items: Sequence[AskedItem], group: list[Name]) -> Requirement | None:
        item = items[group[0].item]
        sentence = self._sentence(group[0])[0]
        if is_a_fact_of_the_job(self._logical(group[0].start)[0], sentence):
            self._drop(item, "not_asked")
            return None
        strength = max(
            (self._strength(name.strength, name.start, *self._sentence(name)) for name in group),
            key=_STRONGEST_FIRST.index,
        )
        self.read_at.extend(name.start for name in group)
        alternatives: dict[str, Alternative] = {}
        for name, years in zip(group, self._years(items, group), strict=True):
            place = Span(name.start, name.end, line_hyphens_kept=True)
            written = self.posting.index.written(place)
            key = comparison_key(written)
            if key not in alternatives or years:
                alternatives[key] = Alternative(name=written, years=years)
        return Requirement(
            kind=item.kind,
            strength=self._unless_replaced(strength, [(it.start, it.end) for it in group]),
            any_of=tuple(alternatives.values()),
            others_accepted=any(items[name.item].others or name.item in self.lost for name in group)
            or shows_more_choices(self.posting.proof, group),
            evidence=self._evidence(group),
        )

    def _years(self, items: Sequence[AskedItem], group: list[Name]) -> Iterator[float | None]:
        """The years of each name: tied to it, or to the bare choice that it is one of."""
        bare = len(group) > 1 and are_bare_choices(self.posting.proof, group)
        first, start, _ = self._sentence(group[0])
        whole = (first, start, start + group[-1].end - group[0].start)
        for name in group:
            item = items[name.item]
            # A degree or a licence has no years of its own, unless years may replace it.
            if name.years is None or (
                item.kind not in ("skill", "experience") and len(item.any_of) == 1
            ):
                yield None
            elif is_tied(*self._sentence(name), name.years) or (
                bare and is_tied(*whole, name.years)
            ):
                yield name.years
            else:
                self._drop(item, "unproven_years")
                yield None

    def _evidence(self, group: list[Name]) -> str:
        sentences: dict[str, None] = {}
        for name in group:
            sentence, start, _ = self._sentence(name)
            if len(sentence) > REQUIREMENT_EVIDENCE_LENGTH:
                first = max(start - REQUIREMENT_EVIDENCE_LENGTH // 3, 0)
                sentence = sentence[first : first + REQUIREMENT_EVIDENCE_LENGTH]
            sentences.setdefault(sentence.strip())
        return " ".join(sentences)[:REQUIREMENT_EVIDENCE_LENGTH].strip()


def _without_repeats(found: Iterable[Requirement]) -> tuple[Requirement, ...]:
    """One requirement for the same names, as strongly as the posting anywhere puts it."""
    kept: dict[tuple[str, float | None, frozenset[str]], Requirement] = {}
    for requirement in found:
        names = frozenset(comparison_key(one.name) for one in requirement.any_of if one.name)
        # Two lengths of experience in no particular thing are two requirements.
        key = ("", None, names) if names else (requirement.kind, requirement.any_of[0].years, names)
        earlier = kept.get(key)
        if earlier is None:
            kept[key] = requirement
            continue
        stronger, weaker = sorted(
            (earlier, requirement), key=lambda one: _STRONGEST_FIRST.index(one.strength)
        )
        # A length said only where the names are asked less strongly stays there.
        if weaker.strength == stronger.strength:
            stronger = _with_the_years_of(stronger, weaker)
        kept[key] = stronger
    return tuple(kept.values())


def _with_the_years_of(kept: Requirement, repeat: Requirement) -> Requirement:
    years = {comparison_key(one.name): one.years for one in repeat.any_of if one.name}
    any_of = tuple(
        one.model_copy(update={"years": one.years or years.get(comparison_key(one.name))})
        if one.name
        else one
        for one in kept.any_of
    )
    return kept.model_copy(update={"any_of": any_of})
