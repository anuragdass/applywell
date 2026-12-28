"""The words that may replace each other, and what makes two forms of a word one."""

import re
import tomllib
from collections.abc import Iterator
from functools import cache
from importlib.resources import files
from typing import Final

from applywell.schemas.wording import Wording
from applywell.services.comparable_text import fold

_ENDINGS: Final = ("ing", "ed", "es", "s", "e")
_SHORTEST_STEM: Final = 3
_CLAUSE_END: Final = re.compile(r"[.!?](?=\s|$)|[,;:()\n]|\b(?:and|but|while)\b")
_WORD: Final = re.compile(r"[^\W_]+(?:['.][^\W_]+)*[+#]*")


@cache
def wording() -> Wording:
    listed = files(__package__).joinpath("wording.toml")
    return Wording.model_validate(tomllib.loads(listed.read_text(encoding="utf-8")))


def stem(word: str) -> str:
    """The same for "plan", "plans", "planned" and "planning", and for no word of another trade."""
    for ending in _ENDINGS:
        if word.endswith(ending) and not word.endswith("ss"):
            left = word.removesuffix(ending)
            if len(left) >= _SHORTEST_STEM:
                word = left
                break
    if len(word) > _SHORTEST_STEM and word[-1] == word[-2]:
        word = word[:-1]
    return f"{word[:-1]}y" if word.endswith("i") else word


def clauses(text: str) -> Iterator[tuple[str, ...]]:
    """The words between two commas or sentence ends, with listed phrases as one word."""
    folded = fold(text)
    for phrase, same in wording().phrases.items():
        folded = re.sub(rf"\b{re.escape(phrase)}\b", same, folded)
    return (tuple(_WORD.findall(clause)) for clause in _CLAUSE_END.split(folded))
