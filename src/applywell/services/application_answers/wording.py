"""The plain words of a question, which punctuation and layout cannot change."""

import re
import unicodedata
from typing import Final

from applywell.services.company_names import without_legal_form

_JOINED: Final = re.compile(r"['`\u2019]")
_NUMBER: Final = re.compile(r"-?[0-9]+(\.[0-9]+)?")
_BETWEEN_WORDS: Final = re.compile(r"[\W_]+")


def names_company(asked: str, company: str | None) -> bool:
    """Whether plain words name the company, also as its own: "Example's"."""
    return _stands_in(plain_words(without_legal_form(company or "")), asked)


def may_name_company(answer: str, company: str | None) -> bool:
    """Also by the first word of its name alone, as people shorten it."""
    name = plain_words(company or "").removeprefix("the ")
    return _stands_in(name.partition(" ")[0], plain_words(answer))


def _stands_in(name: str, words: str) -> bool:
    return bool(name) and re.search(rf"\b{re.escape(name)}s?\b", words) is not None


def is_a_number(text: str) -> bool:
    return _NUMBER.fullmatch(text) is not None


def plain_words(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).casefold()
    return _BETWEEN_WORDS.sub(" ", _JOINED.sub("", folded)).strip()
