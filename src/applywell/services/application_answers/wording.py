"""The plain words of a question, which punctuation and layout cannot change."""

import re
import unicodedata
from typing import Final

_JOINED: Final = re.compile(r"['`\u2019]")
_BETWEEN_WORDS: Final = re.compile(r"[\W_]+")


def plain_words(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).casefold()
    return _BETWEEN_WORDS.sub(" ", _JOINED.sub("", folded)).strip()
