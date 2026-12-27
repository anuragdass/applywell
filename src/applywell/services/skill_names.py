"""What a skill as a resume writes it names. A name proves a skill in a posting only when it
cannot be read another way: a phrase of several words, or one word that the tables say so of."""

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from applywell.schemas.open_jobs import WordSet

_DASHES = r"\s+[-\u2013\u2014]\s+"
_LABEL = re.compile(r"[^:]*:\s+(?P<rest>\S.*)")
_NUMBERING = r"\d{1,2}[.)]\s+"
_BETWEEN_ITEMS = re.compile(
    rf"\s*[;|\u2022\u2023\u25aa\u25cf\u25e6]\s*(?:{_NUMBERING})?|^\s*{_NUMBERING}"
)
# A comma or a slash also joins the words of one name, as in "TCP/IP".
_BETWEEN_PARTS = re.compile(r"\s*[,/]\s*")
_DATED = re.compile(r"(?P<rest>.*?\S)\s+20\d\d")
# More than any line of skills holds. A longer one is not read, so one name cannot ask without end.
_MOST_PARTS = 50
_AROUND_A_NAME = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"(?P<rest>.*[^(\s])\s*\((?P<detail>[^()]*)\)\s*",
        rf"(?P<rest>.*?\S){_DASHES}(?P<detail>\S.*)",
        r"(?:advanced|intermediate|basic|expert|beginner)\s+(?P<rest>.+)",
        r"(?P<rest>.*?[^\d\s.])\s*v?\d+(?:\.(?:\d+|x))*\+?",
        r"(?P<rest>.+?)\s+(?:programming language|programming|language)",
    )
)

type Skill = tuple[WordSet, ...]


def _items(name: str) -> tuple[str, ...]:
    labelled = _LABEL.fullmatch(name)
    items = _BETWEEN_ITEMS.split(labelled["rest"] if labelled else name)
    return tuple(filter(None, items)) or (name,)


def _parts(item: str) -> tuple[str, ...]:
    parts = tuple(filter(None, _BETWEEN_PARTS.split(item)))
    return parts if len(parts) > 1 else ()


def _readable_items(name: str) -> tuple[str, ...]:
    items = _items(name)
    parts = sum(max(len(_parts(item)), 1) for item in items)
    return items if parts <= _MOST_PARTS else ()


def _peeled(text: str) -> Iterator[tuple[str, str | None]]:
    """What is left as one thing around the name after another is taken off, and the detail that
    went with it. Each step is shorter, and there is one way down."""
    while found := next(filter(None, (it.fullmatch(text) for it in _AROUND_A_NAME)), None):
        text = found["rest"]
        yield text, found.groupdict().get("detail")


def texts_read_in(name: str) -> Iterator[str]:
    """Every text whose words the reading of `name` needs."""
    yield name
    for item in _readable_items(name):
        for text in (item, *_parts(item)):
            yield text
            if dated := _DATED.fullmatch(text):
                yield dated["rest"]
            for rest, detail in _peeled(text):
                yield rest
                if detail is not None:
                    yield detail


@dataclass(frozen=True, slots=True)
class Meaning:
    skill: Skill
    said: tuple[WordSet, ...]


@dataclass(frozen=True, slots=True)
class Vocabulary:
    """The tables, and the words of every text that `texts_read_in` gave."""

    words: Mapping[str, WordSet]
    group_of: Mapping[WordSet, Skill]
    known: frozenset[WordSet]

    def is_unmistakable(self, spelling: WordSet) -> bool:
        return len(spelling) > 1 or spelling in self.known

    def meanings(self, name: str) -> tuple[Meaning, ...]:
        items = _readable_items(name)
        if not items:
            return (self._meaning(()),)
        return tuple(meaning for item in items for meaning in self._item(item))

    def _item(self, item: str) -> tuple[Meaning, ...]:
        said = self.words[item]
        if self._is_listed(said):
            return (self._meaning(said),)
        parts = tuple(part for part in _parts(item) if self.words[part])
        if parts and all(map(self._stands_alone, parts)):
            return tuple(map(self._one, parts))
        return (self._one(item),)

    def _stands_alone(self, part: str) -> bool:
        return len(self.words[part]) == 1 or self._from_tables(part) is not None

    def _one(self, text: str) -> Meaning:
        return self._from_tables(text) or self._meaning(self._as_written(text))

    def _as_written(self, text: str) -> WordSet:
        dated = _DATED.fullmatch(text)
        if dated and len(self.words[dated["rest"]]) > 1:
            return self.words[dated["rest"]]
        return self.words[text]

    def _from_tables(self, text: str) -> Meaning | None:
        said = self.words[text]
        if self._is_listed(said):
            return self._meaning(said)
        for rest, detail in _peeled(text):
            said = self.words[rest]
            if detail is not None:
                other = self.words[detail]
                if other in self.group_of.get(said, ()):
                    return self._meaning(said, other)
            if self._is_listed(said):
                return self._meaning(said)
        return None

    def _is_listed(self, said: WordSet) -> bool:
        return said in self.group_of or said in self.known

    def _meaning(self, said: WordSet, *also_said: WordSet) -> Meaning:
        return Meaning(skill=self.group_of.get(said, (said,)), said=(said, *also_said))
