"""Text as it compares, without what cannot change its meaning."""

import unicodedata
from collections.abc import Iterator

_PUNCTUATION_VARIANTS = str.maketrans(
    {
        **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-"),
        **dict.fromkeys("\u2018\u2019\u2032", "'"),
        **dict.fromkeys("\u201c\u201d\u2033", '"'),
    }
)


def fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).translate(_PUNCTUATION_VARIANTS).casefold()


class ComparableText:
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
    return ComparableText(text, keep_line_hyphens=False).key


def _clusters(text: str) -> Iterator[tuple[int, int]]:
    start = 0
    for index in range(1, len(text)):
        if not unicodedata.category(text[index]).startswith("M"):
            yield start, index
            start = index
    if text:
        yield start, len(text)


def _breaks_a_word(text: str, index: int) -> bool:
    return (
        text[index] in "-\u2010"
        and index > 0
        and text[index - 1].isalpha()
        and text[index + 1 : index + 2] == "\n"
        and text[index + 2 : index + 3].isalpha()
    )
