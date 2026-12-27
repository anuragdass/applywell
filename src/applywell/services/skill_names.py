"""What a skill as a resume writes it names. A name proves a skill in a posting only when it
cannot be read another way: a phrase of several words, one word that the tables say so of, or one
that is no ordinary word."""

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import chain

from applywell.schemas.open_jobs import WordSet

_DASHES = r"\s+[-\u2013\u2014]\s+"
_COLON = re.compile(r"\s*:\s+")
_OPENING = re.compile(r"\s*[(\[]")
_NUMBERING = r"\d{1,2}[.)]\s+"
_BETWEEN_ITEMS = re.compile(
    rf"\s*[;|\u2022\u2023\u25aa\u25cf\u25e6]\s*(?:{_NUMBERING})?|^\s*{_NUMBERING}"
)
# A comma or a slash also joins the words of one name, as in "TCP/IP".
_BETWEEN_PARTS = re.compile(r"\s*[,/]\s*")
_COMMA = re.compile(r"\s*,\s*")
_BRACKET = re.compile(r"[()\[\]]")
_DATED = re.compile(r"(?P<rest>.*?\S)\s+20\d\d")
# What stands between two things written as one name.
_BETWEEN_PIECES = re.compile(
    rf"\s*[()\[\],/]\s*|\s*:\s+|\s+(?:\+|&|and|with|using|for)\s+|{_DASHES}", re.IGNORECASE
)
# A shorter word is mostly initials, which different trades read differently.
_FEWEST_LETTERS = 4
# "AI agents" is not "AI": two letters the tables know say too little to stand in for a phrase.
_FEWEST_KNOWN_LETTERS = 3
_A_WORD = re.compile(r"[a-z][a-z0-9]*")
# Words such as "tools and" that stand before or after the name in what details are written about.
_MOST_TRIMMED = 4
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
type Shapes = tuple[re.Pattern[str], ...]


def shapes_around(general: Sequence[str], vendors: Sequence[str]) -> Shapes:
    """The shapes a name is written in, with the general terms that may follow it and the
    vendors that may lead it."""
    followed = rf"(?P<rest>.*?\S)(?:\s+(?:and|&))?\s+(?:{_any(general)})s?"
    led = rf"(?:{_any(vendors)})\s+(?P<rest>\S+)"
    return (*_AROUND_A_NAME, *(re.compile(it, re.IGNORECASE) for it in (followed, led)))


def _any(terms: Sequence[str]) -> str:
    return "|".join(map(re.escape, sorted(terms, key=len, reverse=True)))


def _items(name: str) -> tuple[str, ...]:
    return tuple(filter(None, _BETWEEN_ITEMS.split(name))) or (name,)


def _cut(item: str, separator: re.Pattern[str]) -> tuple[str, ...]:
    """The item cut at each separator outside brackets: what brackets hold belongs to the name
    before them."""
    cuts = [it for it in separator.finditer(item) if not _is_bracketed(item[: it.start()])]
    starts = (0, *(cut.end() for cut in cuts))
    ends = (*(cut.start() for cut in cuts), len(item))
    parts = tuple(filter(None, (item[start:end] for start, end in zip(starts, ends, strict=True))))
    return parts if len(parts) > 1 else ()


def _is_bracketed(before: str) -> bool:
    depth = 0
    for bracket in _BRACKET.findall(before):
        depth = depth + 1 if bracket in "([" else max(depth - 1, 0)
    return depth > 0


@dataclass(frozen=True, slots=True)
class _Detailed:
    """A head, and what is written about it after a colon or in brackets."""

    head: str
    detail: str
    after_colon: bool


def _detailed(text: str) -> _Detailed | None:
    colons = (it for it in _COLON.finditer(text) if not _is_bracketed(text[: it.start()]))
    colon = next(colons, None)
    mark = colon or _OPENING.search(text)
    if not mark:
        return None
    head, detail = text[: mark.start()], text[mark.end() :]
    return _Detailed(head, detail, after_colon=bool(colon)) if head and detail else None


def _trimmed(text: str) -> Iterator[str]:
    """The text with some of its first and of its last words taken off."""
    words = text.split()
    for first in range(min(_MOST_TRIMMED + 1, len(words))):
        for end in range(max(first + 1, len(words) - _MOST_TRIMMED), len(words) + 1):
            if end - first < len(words):
                yield " ".join(words[first:end])


def _pieces(item: str) -> tuple[str, ...]:
    pieces = tuple(filter(None, _BETWEEN_PIECES.split(item)))
    return pieces if len(pieces) > 1 else ()


def _readable_items(name: str) -> tuple[str, ...]:
    items = _items(name)
    # Every comma and slash part is among the pieces.
    pieces = sum(max(len(_pieces(item)), 1) for item in items)
    return items if pieces <= _MOST_PARTS else ()


def _holds(words: WordSet, phrase: WordSet) -> bool:
    return any(words[start : start + len(phrase)] == phrase for start in range(len(words)))


def _peeled(text: str, around: Shapes) -> Iterator[tuple[str, str | None]]:
    """What is left as one thing around the name after another is taken off, and the detail that
    went with it. Each step is shorter, and there is one way down."""
    while found := next(filter(None, (it.fullmatch(text) for it in around)), None):
        text = found["rest"]
        yield text, found.groupdict().get("detail")


def texts_read_in(name: str, around: Shapes) -> Iterator[str]:
    """Every text whose words the reading of `name` needs."""
    yield name
    unread = list(_readable_items(name))
    read: set[str] = set()
    while unread:
        item = unread.pop()
        if item in read:
            continue
        read.add(item)
        wholes = (item, *_cut(item, _COMMA), *_cut(item, _BETWEEN_PARTS))
        parts = (*wholes, *_pieces(item))
        for text in (*parts, *chain.from_iterable(map(_trimmed, parts))):
            yield text
            if dated := _DATED.fullmatch(text):
                yield dated["rest"]
            for rest, detail in _peeled(text, around):
                yield rest
                if detail is not None:
                    yield detail
        unread += parts
        for detailed in filter(None, map(_detailed, wholes)):
            unread += (detailed.head, *_trimmed(detailed.head), detailed.detail)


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
    around: Shapes
    ordinary: frozenset[str]
    listed: frozenset[str]
    unprovable: frozenset[str]
    headings: frozenset[WordSet]
    joining: frozenset[WordSet]
    titles: frozenset[WordSet]

    def is_unmistakable(self, spelling: WordSet) -> bool:
        if len(spelling) > 1 or spelling in self.known:
            return True
        return any(word not in self.listed and self._is_distinctive(word) for word in spelling)

    def meanings(self, name: str) -> tuple[Meaning, ...]:
        items = _readable_items(name)
        if not items:
            return (self._meaning(()),)
        return tuple(meaning for item in items for meaning in self._item(item))

    def _item(self, item: str) -> tuple[Meaning, ...]:
        said = self.words[item]
        if self._is_listed(said):
            return (self._meaning(said),)
        if apart := self._written_apart(item):
            return self._each(apart)
        pieces = (piece for piece in _pieces(item) if self.words[piece])
        named = (
            *self._written_beside(item),
            *filter(None, map(self._named_inside, pieces)),
        )
        main = self._from_tables(item) or self._meaning(self._as_written(item))
        # A longer version of the whole name adds nothing to it.
        others = tuple(
            other
            for other in named
            if other.skill != main.skill and not _holds(other.said[0], main.said[0])
        )
        # A posting that holds the phrase holds the name inside it: both would count it twice.
        inside = [other for other in others if _holds(main.said[0], other.said[0])]
        if not inside:
            return (main, *others)
        if any(self.is_unmistakable(other.said[0]) for other in inside):
            return named
        # No posting is sure to prove what is inside, so the whole stays one way of naming it.
        whole = replace(inside[0], said=(*inside[0].said, main.said[0]))
        return tuple(whole if other is inside[0] else other for other in named)

    def _each(self, texts: Sequence[str]) -> tuple[Meaning, ...]:
        return tuple(meaning for text in texts for meaning in self._item(text))

    def _written_beside(self, item: str) -> Iterator[Meaning]:
        """The names an item holds as they would be read alone: the head before brackets, and a
        phrase listed beside a name or another phrase."""
        parts = self._parts(item)
        phrases = sum(self._is_a_phrase(self.words[part]) for part in parts)
        listed = len(parts) > 1 and (phrases > 1 or any(map(self._holds_a_name, parts)))
        # A sign in a name that lists nothing joins its words, as in "CI/CD (Jenkins)".
        for part in parts if listed else (item,):
            if detailed := _detailed(part):
                yield from self._each(self._heads(detailed))
                yield from self._rows_in(detailed.detail)
            elif listed and self._is_a_phrase(self.words[part]):
                yield self._meaning(self.words[part])

    def _holds_a_name(self, part: str) -> bool:
        said = self.words[part]
        return self._named_inside(part) is not None or (len(said) == 1 and said[0] in self.listed)

    def _rows_in(self, detail: str) -> Iterator[Meaning]:
        """The words among the details that the tables say how to prove. A lone letter there is
        mostly a grade or a class, as in "Hepatitis (C)"."""
        for piece in _pieces(detail) or (detail,):
            said = self.words[piece]
            if self._is_a_row(said) and len(said[0]) > 1:
                yield self._meaning(said)

    def _without_headings(self, said: WordSet) -> WordSet:
        """What is left when headings, and the words that join them, are taken off."""
        for added in (*self.headings, *self.joining):
            if said[-len(added) :] == added:
                return self._without_headings(said[: -len(added)])
        for added in (*self.headings, *self.joining):
            rest = said[len(added) :]
            if said[: len(added)] == added and (added in self.joining or rest[:1] in self.joining):
                return self._without_headings(rest)
        return said

    def _is_a_phrase(self, said: WordSet) -> bool:
        """Several words, none a lone letter as in "A/B testing", that do not end as a label."""
        return len(said) > 1 and min(map(len, said)) > 1 and self._without_headings(said) == said

    def _named_by(self, head: str, *, before_colon: bool = False) -> str | None:
        """The text that names the skill in what details are written about. A label such as
        "Soft skills" has none."""
        if detailed := _detailed(head):
            return self._named_by(detailed.head, before_colon=before_colon)
        said = self.words[head]
        if self._is_listed(said):
            return head
        core = () if said in self.titles else self._without_headings(said)
        trimmed = (it for it in _trimmed(head) if self.words[it] == core)
        name = head if core == said else next(trimmed, None)
        if not core or name is None:
            return None
        if len(core) > 1:
            return name
        word = core[0]
        # "Spanish (native)" is a skill with details; "Strong:" and the "soft" left of "Soft
        # skills" are one only if something says so.
        if core == said and not before_colon:
            return None if word in self.unprovable else name
        known = self._from_tables(name) or word in self.listed or self._names(word)
        return name if known else None

    def _heads(self, detailed: _Detailed) -> tuple[str, ...]:
        """What names a skill among what details are written about. A label among the things a
        comma or a slash joins there is left out, as in "Education / Training"."""
        head = detailed.head
        said = self.words[head]
        # A lone letter is a part of a name, as in "A/B testing".
        if self._is_listed(said) or (said and min(map(len, said)) == 1):
            return (head,)
        return tuple(
            name
            for part in _cut(head, _BETWEEN_PARTS) or (head,)
            if (name := self._named_by(part, before_colon=detailed.after_colon))
        )

    def _written_apart(self, item: str) -> tuple[str, ...]:
        """The texts to read in place of an item that is a list, or a label and what it names."""
        detailed = _detailed(item)
        heads = self._heads(detailed) if detailed else ()
        if detailed and detailed.after_colon and not heads:
            return (detailed.detail,)
        listed = _cut(item, _COMMA)
        if any(map(_detailed, listed)):
            return listed
        parts = self._parts(item)
        if parts and all(map(self._stands_alone, parts)):
            return parts
        if detailed and detailed.after_colon:
            return (*heads, detailed.detail)
        if detailed and not heads:
            return (detailed.detail,)
        return ()

    def _parts(self, item: str) -> tuple[str, ...]:
        return tuple(part for part in _cut(item, _BETWEEN_PARTS) if self.words[part])

    def _stands_alone(self, part: str) -> bool:
        return len(self.words[part]) == 1 or self._from_tables(part) is not None

    def _as_written(self, text: str) -> WordSet:
        dated = _DATED.fullmatch(text)
        if dated and len(self.words[dated["rest"]]) > 1:
            return self.words[dated["rest"]]
        return self.words[text]

    def _from_tables(self, text: str) -> Meaning | None:
        """What the tables, or a distinctive word, say the text or a part around it is."""
        said_in_full = said = self.words[text]
        if self._is_listed(said):
            return self._meaning(said)
        for rest, detail in _peeled(text, _AROUND_A_NAME):
            said = self.words[rest]
            if detail is not None:
                other = self.words[detail]
                if other in self.group_of.get(said, ()):
                    return self._meaning(said, other)
            if self._is_listed(said):
                return self._meaning(said)
        # A term or a vendor is taken off only where a name is left: "React development" stays.
        # Only whole words are taken off: the 2 of "EC2" is no version.
        names = [
            self.words[rest]
            for rest, _ in _peeled(text, self.around)
            if _holds(said_in_full, self.words[rest])
            and self._is_a_name(rest)
            and not self._is_a_row(self.words[rest])
        ]
        return self._meaning(names[-1]) if names else None

    def _named_inside(self, piece: str) -> Meaning | None:
        """Only a name is taken from inside a longer one: never an ordinary word, nor initials
        the tables do not know as a name by themselves."""
        name = self._named_by(piece)
        if name is None:
            return None
        found = self._from_tables(name)
        if found is None and self._is_a_name(name):
            found = self._meaning(self.words[name])
        if found is None:
            return None
        said = found.said[0]
        return found if len(said) > 1 or self._names(said[0]) else None

    def _is_a_row(self, said: WordSet) -> bool:
        """One word that needs proof, so it cannot stand in for a longer phrase."""
        return len(said) == 1 and said[0] in self.listed

    def _is_a_name(self, text: str) -> bool:
        return any(map(self._names, self.words[text]))

    def _names(self, word: str) -> bool:
        if (word,) in self.known:
            return len(word) >= _FEWEST_KNOWN_LETTERS
        return self._is_distinctive(word)

    def _is_distinctive(self, word: str) -> bool:
        return (
            len(word) >= _FEWEST_LETTERS
            and _A_WORD.fullmatch(word) is not None
            and word not in self.ordinary
            and word not in self.unprovable
        )

    def _is_listed(self, said: WordSet) -> bool:
        return said in self.group_of or said in self.known

    def _meaning(self, said: WordSet, *also_said: WordSet) -> Meaning:
        return Meaning(skill=self.group_of.get(said, (said,)), said=(said, *also_said))
