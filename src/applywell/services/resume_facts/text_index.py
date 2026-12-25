"""Finds quoted text in a resume, forgiving only what cannot change its meaning."""

import re
import unicodedata
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import pairwise

_PUNCTUATION_VARIANTS = str.maketrans(
    {
        **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-"),
        **dict.fromkeys("\u2018\u2019\u2032", "'"),
        **dict.fromkeys("\u201c\u201d\u2033", '"'),
    }
)
BULLETS = tuple("\u2022\u2023\u2043\u2219\u25aa\u25cf\u25e6*-\u2013")
# A short quote can be anywhere; no more places than this are looked at.
_MOST_PLACES = 50
_PARTS_OF_A_WORD = "+#%"
_WORD_JOINERS = ".-'\u2019_\u2010\u2011"
# A line that ends with one of these is unfinished.
_CONNECTIVES = frozenset(
    {"&", "a", "across", "an", "and", "by", "for", "from", "in", "into", "of", "on", "or"}
    | {"the", "to", "using", "with"}
)


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    line_hyphens_kept: bool

    def contains(self, other: Span) -> bool:
        return self.start <= other.start and other.end <= self.end

    def overlaps(self, other: Span) -> bool:
        return self.start < other.end and other.start < self.end


def fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).translate(_PUNCTUATION_VARIANTS).casefold()


def _clusters(text: str) -> Iterator[tuple[int, int]]:
    start = 0
    for index in range(1, len(text)):
        if not unicodedata.category(text[index]).startswith("M"):
            yield start, index
            start = index
    if text:
        yield start, len(text)


_WORD_BREAK = re.compile(r"(?<=[^\W\d_])[-\u2010]\n(?=[^\W\d_])")


def _breaks_a_word(text: str, index: int) -> bool:
    return (
        text[index] in "-\u2010"
        and index > 0
        and text[index - 1].isalpha()
        and text[index + 1 : index + 2] == "\n"
        and text[index + 2 : index + 3].isalpha()
    )


def wraps(line: str, following: str) -> bool:
    words = line.split()
    rest = following.lstrip()
    if not words or not rest:
        return False
    last = words[-1]
    hyphenated = len(last) > 1 and last[-1] in "-\u2010" and last[-2].isalpha()
    return hyphenated or rest[0].islower() or last.casefold() in _CONNECTIVES


class _Comparable:
    """The text without layout and letter case, remembering where each character came from."""

    def __init__(self, text: str, *, keep_line_hyphens: bool) -> None:
        characters: list[str] = []
        self.starts: list[int] = []
        self.ends: list[int] = []
        spaced = False
        for start, end in _clusters(text):
            cluster = text[start:end]
            if cluster.isspace():
                spaced = True
                continue
            if not keep_line_hyphens and _breaks_a_word(text, start):
                continue
            for character in fold(cluster):
                if unicodedata.category(character) == "Cf" or character.isspace():
                    continue
                # "1 000" and "1000" differ; other spacing is often a fault of the file.
                if spaced and characters and characters[-1].isdigit() and character.isdigit():
                    characters.append(" ")
                    self.starts.append(start)
                    self.ends.append(start)
                spaced = False
                characters.append(character)
                self.starts.append(start)
                self.ends.append(end)
        self.key = "".join(characters)


def comparison_key(text: str) -> str:
    return _Comparable(text, keep_line_hyphens=False).key


class TextIndex:
    def __init__(self, text: str, excluded: tuple[tuple[int, int], ...] = ()) -> None:
        self.text = text
        self.excluded = excluded
        self._variants = tuple(
            (kept, _Comparable(text, keep_line_hyphens=kept)) for kept in (False, True)
        )

    def occurrences(self, quote: str, within: Span | None = None) -> tuple[Span, ...]:
        needle = comparison_key(quote)
        if not needle:
            return ()
        found: dict[tuple[int, int], Span] = {}
        for kept, variant in self._variants:
            first, last = 0, len(variant.key)
            if within:
                first = bisect_left(variant.starts, within.start)
                last = bisect_right(variant.ends, within.end)
            position = variant.key.find(needle, first, last)
            while position >= 0 and len(found) < _MOST_PLACES:
                start = variant.starts[position]
                end = variant.ends[position + len(needle) - 1]
                span = Span(start, end, kept)
                if not self.is_excluded(span):
                    found.setdefault((start, end), span)
                position = variant.key.find(needle, position + 1, last)
        return tuple(found[place] for place in sorted(found))

    def is_excluded(self, span: Span) -> bool:
        return any(start <= span.start and span.end <= end for start, end in self.excluded)

    def find_words(self, value: str, within: Span) -> Span | None:
        """The value as whole words inside a span, never part of a longer word or number."""
        return next(iter(self.all_words(value, within)), None)

    def find_broken_words(self, value: str, within: Span) -> Span | None:
        """Like `find_words`, also over line breaks that may or may not be one wrapped line."""
        return next(
            (span for span in self._whole(value, within) if not self._crosses_a_blank_line(span)),
            None,
        )

    def all_words(self, value: str, within: Span) -> tuple[Span, ...]:
        return tuple(span for span in self._whole(value, within) if not self.joins_lines(span))

    def _whole(self, value: str, within: Span) -> Iterator[Span]:
        if not any(map(str.isalnum, value)):
            return iter(())
        return (span for span in self.occurrences(value, within) if self._is_whole(span))

    def _crosses_a_blank_line(self, span: Span) -> bool:
        return any(not line.strip() for line in self.text[span.start : span.end].split("\n"))

    def joins_lines(self, span: Span) -> bool:
        """Whether a span runs over a line break that is not clearly one wrapped sentence."""
        lines = self.text[span.start : span.end].split("\n")
        return not all(wraps(line, following) for line, following in pairwise(lines))

    def all_lines(self) -> tuple[Span, ...]:
        found: list[Span] = []
        start = 0
        for line in self.text.split("\n"):
            found.append(Span(start, start + len(line), line_hyphens_kept=True))
            start += len(line) + 1
        return tuple(found)

    def lines(self, span: Span) -> Span:
        """The whole lines that a span touches."""
        start = self.text.rfind("\n", 0, span.start) + 1
        end = self.text.find("\n", span.end)
        return Span(start, len(self.text) if end < 0 else end, span.line_hyphens_kept)

    def written(self, span: Span) -> str:
        """The words of a span as the resume writes them, on one line."""
        piece = self.text[span.start : span.end]
        hyphen = "-" if span.line_hyphens_kept else ""
        return " ".join(_WORD_BREAK.sub(hyphen, piece).split())

    def _is_whole(self, span: Span) -> bool:
        return not (
            self._continues(span.start, span.start - 1, -1)
            or self._continues(span.end - 1, span.end, 1)
        )

    def _continues(self, edge: int, beyond: int, step: int) -> bool:
        if not (self._is_word(edge) and 0 <= beyond < len(self.text)):
            return False
        if self._is_word(beyond):
            return True
        further = beyond + step
        if not self._is_word(further):
            return False
        if self.text[beyond] == ",":
            return self.text[edge].isdigit() and self.text[further].isdigit()
        return self.text[beyond] in _WORD_JOINERS

    def _is_word(self, index: int) -> bool:
        if not 0 <= index < len(self.text):
            return False
        character = self.text[index]
        return unicodedata.category(character)[0] in "LNM" or character in _PARTS_OF_A_WORD
