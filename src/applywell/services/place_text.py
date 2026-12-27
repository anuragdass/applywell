import re
from collections.abc import Container, Iterator
from dataclasses import dataclass, field

from applywell.services.place_names import Gazetteer, Meaning, fold

_WORD = re.compile(r"[^\W_]+")
_DOTTED = re.compile(r"\b(?:[^\W\d_]\.){2,}")
_DASHES = re.compile("[\u2010-\u2015\u2212\ufe58\ufe63\uff0d]")
_CODE_LENGTH = 2
_BREAKS = frozenset("|;/&+\u2022\u00b7\n\uff0f\uff5c")
_PARTS = frozenset(",:()[]{}\uff08\uff09\uff0c")
_OPENING = frozenset("([{\uff08")
_CLOSING = frozenset(")]}\uff09")
_LIST_ENDS = frozenset("|;\n\u2022\u00b7\uff5c")
_CLAUSE_ENDS = _LIST_ENDS | _OPENING | _CLOSING | frozenset(",\uff0c")
_NEGATIONS = frozenset(
    {"excluding", "excludes", "except", "excl", "ex", "not", "non", "no", "outside", "without"}
)
# "US shift" and "UK hours" say when to work, not where.
_TIMES = frozenset(
    {"shift", "shifts", "hours", "time", "timezone", "timezones", "overlap"}
    | {"est", "edt", "cst", "cdt", "mst", "mdt", "pst", "pdt", "ist", "gmt", "bst", "cet"}
)
_CONNECTORS = frozenset({"and", "or"})
# Also everyday words, so they are codes only in capitals and at the end of what they belong to.
_WORD_CODES = frozenset({"in", "or", "on"})
_HYPHENATED_AFTER_THEM = frozenset({"office", "person", "site"})
_WORK_STYLES = frozenset(
    {"hybrid", "onsite", "office", "offices", "hq", "headquarters", "in", "on", "site", "the"}
)
_FILLERS = _WORK_STYLES | frozenset(
    {"remote", "metro", "area", "greater", "bay", "based", "mso", "hub"}
)


@dataclass(frozen=True, slots=True)
class Item:
    name: tuple[str, ...]
    meaning: Meaning | None
    hyphenated: bool
    capital: bool


@dataclass(slots=True)
class Part:
    in_brackets: bool = False
    words: list[str] = field(default_factory=list)
    items: list[Item] = field(default_factory=list)

    @property
    def is_work_style(self) -> bool:
        return all(word in _WORK_STYLES for word in self.words)

    @property
    def is_remote(self) -> bool:
        return "remote" in self.words


type Stretch = list[Part]


@dataclass(frozen=True, slots=True)
class _Word:
    written: str
    folded: str
    gap: str
    gap_after: str


def split_places(text: str, gazetteer: Gazetteer) -> list[Stretch]:
    plain = _DOTTED.sub(
        lambda found: found[0].replace(".", "").upper(),
        _DASHES.sub("-", fold(text)),
    ).replace(".", "")
    words = tuple(_words(plain))
    mixed_case = any(character.islower() for character in plain)
    asides = _asides(words)
    stretches: list[Stretch] = [[Part()]]
    index = 0
    while index < len(words):
        word = words[index]
        _open(stretches, word.gap)
        if index in asides:
            if not asides[index]:
                _add(stretches[-1][-1], words[index : index + 1], None)
            index += 1
            continue
        meaning, taken = _match(words, index, gazetteer, asides, mixed_case=mixed_case)
        if meaning is None and word.folded in _CONNECTORS:
            stretches.append([Part()])
        else:
            _add(stretches[-1][-1], words[index : index + taken], meaning)
        index += taken
    return [kept for stretch in stretches if (kept := [part for part in stretch if part.words])]


def _add(part: Part, words: tuple[_Word, ...], meaning: Meaning | None) -> None:
    first = words[0]
    part.words.extend(word.folded for word in words)
    if meaning is not None or first.folded not in _FILLERS:
        capital = first.written.isupper()
        name = tuple(word.folded for word in words)
        part.items.append(Item(name, meaning, hyphenated="-" in first.gap, capital=capital))


def _asides(words: tuple[_Word, ...]) -> dict[int, bool]:
    # Each value says whether brackets hold the word: outside them it stays unplaced text.
    depths = tuple(_depths(words))
    asides: dict[int, bool] = {}
    excluded_at: int | None = None
    for index, word in enumerate(words):
        if excluded_at is not None and (
            depths[index] < excluded_at or _LIST_ENDS.intersection(word.gap)
        ):
            excluded_at = None
        if excluded_at is None and _negates(word):
            excluded_at = depths[index]
        if excluded_at is not None:
            asides[index] = excluded_at > 0
    for clause in _clauses(words):
        if any(words[index].folded in _TIMES for index in clause):
            asides.update((index, depths[index] > 0) for index in clause)
    return asides


def _negates(word: _Word) -> bool:
    # "NO-Oslo" is Norway.
    return word.folded in _NEGATIONS and (word.folded != "no" or word.gap_after.isspace())


def _depths(words: tuple[_Word, ...]) -> Iterator[int]:
    depth = 0
    for word in words:
        for character in word.gap:
            depth += (character in _OPENING) - (character in _CLOSING)
            depth = max(depth, 0)
        yield depth


def _clauses(words: tuple[_Word, ...]) -> Iterator[range]:
    start = 0
    for index, word in enumerate(words):
        spaced_dash = word.gap.strip() == "-" and word.gap != "-"
        if index > start and (spaced_dash or _CLAUSE_ENDS.intersection(word.gap)):
            yield range(start, index)
            start = index
    yield range(start, len(words))


def _words(text: str) -> Iterator[_Word]:
    found = tuple(_WORD.finditer(text))
    ends = [0, *(match.end() for match in found)]
    gaps = [text[end : match.start()] for end, match in zip(ends, found, strict=False)]
    gaps.append(text[ends[-1] :])
    for position, match in enumerate(found):
        yield _Word(match[0], match[0].casefold(), gaps[position], gaps[position + 1])


def _open(stretches: list[Stretch], gap: str) -> None:
    if _BREAKS.intersection(gap):
        stretches.append([Part()])
    elif _PARTS.intersection(gap):
        stretches[-1].append(Part(in_brackets="(" in gap or "[" in gap))


def _match(
    words: tuple[_Word, ...],
    start: int,
    gazetteer: Gazetteer,
    asides: Container[int],
    *,
    mixed_case: bool,
) -> tuple[Meaning | None, int]:
    end = start + 1
    longest = gazetteer.longest_from.get(words[start].folded, 0)
    while end < min(len(words), start + longest) and end not in asides and _joins(words[end].gap):
        end += 1
    for stop in range(end, start, -1):
        meaning = gazetteer.names.get(tuple(word.folded for word in words[start:stop]))
        if meaning is None:
            continue
        if stop - start == 1 and len(words[start].folded) == _CODE_LENGTH:
            return (meaning if _is_meant(words, start, mixed_case=mixed_case) else None), 1
        return meaning, stop - start
    word = words[start]
    if len(word.folded) == _CODE_LENGTH and _is_meant(words, start, mixed_case=mixed_case):
        return gazetteer.codes.get(word.folded), 1
    return None, 1


def _joins(gap: str) -> bool:
    return all(character.isspace() or character == "-" for character in gap) and "\n" not in gap


def _is_meant(words: tuple[_Word, ...], index: int, *, mixed_case: bool) -> bool:
    word = words[index]
    spaced_before = index > 0 and word.gap.isspace()
    spaced_after = index + 1 < len(words) and word.gap_after.isspace()
    if word.folded in _WORD_CODES:
        tied = word.gap_after == "-" and index + 1 < len(words)
        phrase = tied and words[index + 1].folded in _HYPHENATED_AFTER_THEM
        return word.written.isupper() and not (spaced_after or phrase)
    if mixed_case and word.written.isupper():
        return True
    if word.folded not in ("us", "uk") and not word.written.isupper() and spaced_before:
        return False
    neighbours = (
        *((words[index - 1],) if spaced_before else ()),
        *((words[index + 1],) if spaced_after else ()),
    )
    return all(neighbour.folded in _FILLERS for neighbour in neighbours)
