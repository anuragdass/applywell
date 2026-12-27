import re
import tomllib
from collections import defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from types import MappingProxyType

from applywell.schemas.job_traits import JobLevels, LevelWords
from applywell.schemas.profile import LEVELS, Level
from applywell.services.place_names import fold, words_of

_WORD = re.compile(r"[^\W_]+")
_JOINS = re.compile(r"[\s.'\u2019-]*")


@dataclass(frozen=True, slots=True)
class _Title:
    words: tuple[str, ...]
    joined: tuple[bool, ...]
    """Whether each word follows the one before it without punctuation between them."""

    def has(self, phrase: tuple[str, ...], start: int) -> bool:
        stop = start + len(phrase)
        return self.words[start:stop] == phrase and all(self.joined[start + 1 : stop])


@dataclass(frozen=True, slots=True)
class _Table:
    level_of_another: tuple[tuple[str, ...], ...]
    phrases_from: Mapping[str, tuple[tuple[tuple[str, ...], LevelWords], ...]]


@cache
def _table() -> _Table:
    listed = files(__package__).joinpath("job_levels.toml")
    levels = JobLevels.model_validate(tomllib.loads(listed.read_text(encoding="utf-8")))
    phrases: defaultdict[str, list[tuple[tuple[str, ...], LevelWords]]] = defaultdict(list)
    for entry in levels.level:
        for phrase in map(words_of, entry.words):
            phrases[phrase[0]].append((phrase, entry))
    return _Table(
        level_of_another=tuple(map(words_of, levels.level_of_another)),
        phrases_from=MappingProxyType({word: tuple(found) for word, found in phrases.items()}),
    )


def read_levels(title: str) -> tuple[Level, ...]:
    """The levels a job title states, the lowest first."""
    table = _table()
    read = _read_words(title)
    starts = range(len(read.words))
    if any(read.has(phrase, start) for phrase in table.level_of_another for start in starts):
        return ()
    stated = {entry.name: entry for entry in _entries_in(read, table)}
    if all(entry.says_nothing_alone for entry in stated.values()):
        return ()
    return tuple(level for level in LEVELS if level in stated)


def _read_words(title: str) -> _Title:
    text = fold(title).casefold()
    found = tuple(_WORD.finditer(text))
    ends = (0, *(match.end() for match in found))
    return _Title(
        words=tuple(match[0] for match in found),
        joined=tuple(
            _JOINS.fullmatch(text, end, match.start()) is not None
            for end, match in zip(ends, found, strict=False)
        ),
    )


def _entries_in(title: _Title, table: _Table) -> Iterator[LevelWords]:
    for start, word in enumerate(title.words):
        for phrase, entry in table.phrases_from.get(word, ()):
            if title.has(phrase, start) and _counts(title, start, start + len(phrase), entry):
                yield entry


def _counts(title: _Title, start: int, stop: int, entry: LevelWords) -> bool:
    before = title.words[start - 1] if start else None
    after = title.words[stop] if stop < len(title.words) else None
    if before in entry.not_after and title.joined[start]:
        return False
    if after in entry.not_before and title.joined[stop]:
        return False
    needs_a_neighbour = entry.only_before or entry.only_after
    return not needs_a_neighbour or after in entry.only_before or before in entry.only_after
