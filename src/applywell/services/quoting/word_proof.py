"""Whether words that a model wrote hold a number or a name that their source does not."""

import re
from typing import Final

from applywell.services.comparable_text import fold

_SENTENCE_START: Final = re.compile(r"(?:^|[.!?:]\s+|\n\s*)[\"'(]*([^\W\d_]+)")
_NAME: Final = re.compile(r"\w*[A-Z]\w*(?:[+#]+)?")
_WORD: Final = re.compile(r"\w+[+#]*")
_NUMBER: Final = re.compile(r"\w*\d(?:[\w.,:/]*\w)?")


def words_of(text: str) -> tuple[str, ...]:
    """Without punctuation and letter case. C, C++ and C# stay three words."""
    return tuple(_WORD.findall(fold(text)))


def numbers_of(text: str) -> frozenset[str]:
    """As they are written, such as 12, 3.5 and the EC2 of a name."""
    return frozenset(_NUMBER.findall(fold(text)))


def adds_a_number_or_name(text: str, source: str, *, allowed: frozenset[str] = frozenset()) -> bool:
    """A plain word that begins a sentence is written with a capital and is no name for it."""
    if not numbers_of(text) <= numbers_of(source):
        return True
    known = set(words_of(source)) | allowed
    starts = {match.start(1) for match in _SENTENCE_START.finditer(text)}
    return any(
        not known.issuperset(words_of(name.group()))
        for name in _NAME.finditer(text)
        if name.start() not in starts or name.group()[1:].casefold() != name.group()[1:]
    )
