import unicodedata

from pydantic import BaseModel, ConfigDict
from pydantic_core import PydanticCustomError

UNSTORABLE_TEXT = "unstorable_text"
NAME_MAX_LENGTH = 200
SHORT_NAME_MAX_LENGTH = 100
# Cleaning costs time, so what is far too long is refused before it, with room for what it removes.
UNCLEANED_FACTOR = 4

# Zero-width joiners change how Indic and Arabic-script names are written, so they stay.
_JOINERS = "\u200c\u200d"
INVISIBLE_LETTERS = "\u115f\u1160\u3164\uffa0"
_UNSTORABLE_CATEGORIES = frozenset({"Cc", "Cs", "Co", "Cn"})


class ProfileModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


def clean_line(text: str) -> str:
    visible = "".join(character for character in text if not _is_invisible(character))
    line = unicodedata.normalize("NFC", " ".join(visible.split()))
    _refuse_unstorable(line)
    return line


def _refuse_unstorable(text: str) -> None:
    if any(unicodedata.category(character) in _UNSTORABLE_CATEGORIES for character in text):
        raise PydanticCustomError(UNSTORABLE_TEXT, "has characters that cannot be stored")


def _is_invisible(character: str) -> bool:
    if character in _JOINERS:
        return False
    return character in INVISIBLE_LETTERS or unicodedata.category(character) == "Cf"
