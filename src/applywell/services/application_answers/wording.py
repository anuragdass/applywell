"""The plain words of a question, which punctuation and layout cannot change."""

import re
import unicodedata
from typing import Final

_JOINED: Final = re.compile(r"['`\u2019]")
_BETWEEN_WORDS: Final = re.compile(r"[\W_]+")


def names_company(asked: str, company: str | None) -> bool:
    """Whether plain words name the company, also as its own: "Example's"."""
    name = plain_words(company or "")
    return bool(name) and re.search(rf"\b{re.escape(name)}s?\b", asked) is not None


def plain_words(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).casefold()
    return _BETWEEN_WORDS.sub(" ", _JOINED.sub("", folded)).strip()
