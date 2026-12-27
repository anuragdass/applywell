"""Which postings of one board are one job: a title, the years asked and alike text."""

import heapq
import re
import unicodedata
import zlib
from array import array
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Final
from uuid import UUID, uuid7

SHINGLE_WORDS: Final = 5
ALIKE_AT_LEAST: Final = 0.8
# Equal texts shorter than this say too little to make two postings one job.
FEWEST_SHINGLES: Final = 30
_SKETCH_SIZE: Final = 512
_CHARACTERS_READ: Final = 40_000
_FOUNDERS_TRIED: Final = 5
# Scripts written without spaces between words: each character counts as a word.
_UNSPACED: Final = "\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff"
_WORD: Final = re.compile(rf"[{_UNSPACED}]|[^\s{_UNSPACED}]+")

type Sketch = bytes


@dataclass(frozen=True, slots=True, kw_only=True)
class Member:
    """A stored or newly listed posting. One that is not `listed` keeps the id it has."""

    key: str
    title: str
    minimum_years: float | None
    stored: UUID | None
    age: str
    listed: bool
    changed: bool
    description: Callable[[], Sketch] = field(repr=False)


@dataclass(frozen=True, slots=True)
class Founder:
    """The posting a stored group began with, and how many stored postings hold its id."""

    member: Member
    size: int


def text_sketch(description: str) -> Sketch:
    """The smallest hashes of the runs of words, which stand for the whole text."""
    text = unicodedata.normalize("NFKC", description[:_CHARACTERS_READ]).casefold()
    words = _WORD.findall(text)
    shingles = {
        zlib.crc32(" ".join(words[start : start + SHINGLE_WORDS]).encode("utf-8", "replace"))
        for start in range(len(words) - SHINGLE_WORDS + 1)
    }
    return array("I", sorted(heapq.nsmallest(_SKETCH_SIZE, shingles))).tobytes()


def likeness(first: frozenset[int], second: frozenset[int]) -> float:
    """The share of runs of words two texts have in common, as their sketches estimate it."""
    if min(len(first), len(second)) < FEWEST_SHINGLES:
        return 0.0
    shared = first & second
    # Far from alike whatever the sample says: spares sorting the union of two unrelated texts.
    if len(shared) < min(len(first), len(second)) * ALIKE_AT_LEAST / 2:
        return 0.0
    union = first | second
    if len(union) <= _SKETCH_SIZE:
        return len(shared) / len(union)
    last = heapq.nsmallest(_SKETCH_SIZE, union)[-1]
    return sum(value <= last for value in shared) / _SKETCH_SIZE


def title_key(title: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", title).casefold().split())


def group_same_jobs(
    members: Sequence[Member], founders: dict[UUID, Founder]
) -> Iterator[dict[str, UUID]]:
    """Title by title, the ids of the listed postings that differ from the stored ones, by key."""
    by_title: defaultdict[str, list[Member]] = defaultdict(list)
    for member in members:
        by_title[title_key(member.title)].append(member)
    owners = _owners(by_title)
    owned: defaultdict[str, set[UUID]] = defaultdict(set)
    for stored, title in owners.items():
        owned[title].add(stored)
    for title, alike_titled in by_title.items():
        ids = _Title(title, alike_titled, founders, owned[title]).ids()
        yield {
            member.key: job_id
            for member, job_id in ids
            if member.listed and member.stored != job_id
        }


def _owners(by_title: dict[str, list[Member]]) -> dict[UUID, str]:
    """A stored id whose postings now differ in title stays with the title most of them have."""
    held: defaultdict[UUID, Counter[str]] = defaultdict(Counter)
    # Where two titles hold as many, the one with the oldest posting is counted first and wins.
    for title, members in sorted(by_title.items(), key=lambda item: min(it.age for it in item[1])):
        for member in members:
            if member.stored is not None:
                held[member.stored][title] += 1
    return {stored: titles.most_common(1)[0][0] for stored, titles in held.items()}


@dataclass(slots=True)
class _Group:
    job_id: UUID
    text: frozenset[int]
    minimum_years: float | None

    def takes(self, member: Member) -> bool:
        return (
            self.minimum_years is None
            or member.minimum_years is None
            or self.minimum_years == member.minimum_years
        )

    def add(self, member: Member) -> None:
        if self.minimum_years is None:
            self.minimum_years = member.minimum_years


class _Title:
    """The postings of one title, grouped around one posting each, never through a chain."""

    def __init__(
        self, title: str, members: list[Member], founders: dict[UUID, Founder], owned: set[UUID]
    ) -> None:
        self._title = title
        self._members = members
        self._founders = founders
        self._owned = owned
        self._texts: dict[str, frozenset[int]] = {}
        self._groups: list[_Group] = []
        self._taken: set[UUID] = set()
        self._ids: dict[str, tuple[Member, UUID]] = {}

    def ids(self) -> Iterable[tuple[Member, UUID]]:
        if len(self._members) == 1 and not self._has_company(self._members[0]):
            member = self._members[0]
            own = member.stored if member.stored in self._owned else None
            return ((member, own or uuid7()),)
        for stored in sorted(self._owned, key=self._founding_age):
            self._keep(stored)
        loose = (member for member in self._members if member.key not in self._ids)
        # Those that would keep their id come first, so that others join them and not the reverse.
        free = self._owned - self._taken
        for member in sorted(loose, key=lambda it: (it.listed, it.stored not in free, it.age)):
            self._place(member)
        return self._ids.values()

    def _has_company(self, member: Member) -> bool:
        founder = None if member.stored is None else self._founders.get(member.stored)
        return founder is not None and founder.size > 1

    def _founding_age(self, stored: UUID) -> str:
        founder = self._founders.get(stored)
        return str(stored) if founder is None else founder.member.age

    def _keep(self, stored: UUID) -> None:
        """A group that was stored goes on around the posting most of its postings are like."""
        founder = self._founders.get(stored)
        if founder is None or founder.size == 1:
            return
        held = sorted(
            (member for member in self._members if member.stored == stored),
            key=lambda member: (member.changed, member.age),
        )
        here = {member.key for member in held}
        choices = held
        # A founder that closed is compared with too: its text no longer changes.
        if founder.member.key not in here and title_key(founder.member.title) == self._title:
            choices = [founder.member, *held]
        best_score, best_group, best_covered = 0, None, []
        for choice in choices[:_FOUNDERS_TRIED]:
            group = _Group(stored, self._text(choice), choice.minimum_years)
            covered = self._covered(group, choice, held)
            # A founder that is closed counts for itself, as one that is still read does.
            score = len(covered) + (choice.key not in here)
            if score > best_score:
                best_score, best_group, best_covered = score, group, covered
            if best_score * 2 > len(choices):
                break
        if best_group is None:
            return
        self._groups.append(best_group)
        self._taken.add(stored)
        for member in best_covered:
            self._ids[member.key] = (member, stored)

    def _covered(self, group: _Group, choice: Member, held: Sequence[Member]) -> list[Member]:
        covered = []
        for member in held:
            itself = member.key == choice.key
            if itself or (
                group.takes(member) and likeness(group.text, self._text(member)) >= ALIKE_AT_LEAST
            ):
                group.add(member)
                covered.append(member)
        return covered

    def _place(self, member: Member) -> None:
        text = self._text(member)
        found = max(
            ((likeness(group.text, text), group) for group in self._groups if group.takes(member)),
            key=lambda scored: scored[0],
            default=None,
        )
        alike = None if found is None or found[0] < ALIKE_AT_LEAST else found[1]
        if not member.listed and member.stored is not None:
            # Keeps its id; it stands for others only where no group has taken that id.
            if alike is None and member.stored not in self._taken:
                self._start(member.stored, text, member)
            self._ids[member.key] = (member, member.stored)
        elif alike is not None:
            alike.add(member)
            self._ids[member.key] = (member, alike.job_id)
        else:
            free = member.stored in self._owned and member.stored not in self._taken
            job_id = member.stored if free and member.stored is not None else uuid7()
            self._start(job_id, text, member)
            self._ids[member.key] = (member, job_id)

    def _start(self, job_id: UUID, text: frozenset[int], member: Member) -> None:
        self._groups.append(_Group(job_id, text, member.minimum_years))
        self._taken.add(job_id)

    def _text(self, member: Member) -> frozenset[int]:
        text = self._texts.get(member.key)
        if text is None:
            text = self._texts[member.key] = frozenset(array("I", member.description()))
        return text
