import re
import unicodedata
from typing import Annotated

from pydantic import AfterValidator

CONTROLS = r"\x00-\x1f\x7f-\x9f"
TURNS_THE_DIRECTION = r"\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069"
SHOWN_AS_A_SPACE = re.compile(r"[\u115f\u1160\u2800\u3164\uffa0]")
WITHOUT_WIDTH = r"\u00ad\u180e\u200b\u2060-\u2064\u206a-\u206f\ufeff\ufff9-\ufffb"
REMOVED = re.compile(f"[{CONTROLS}{TURNS_THE_DIRECTION}{WITHOUT_WIDTH}]")
SEEN_CATEGORIES = frozenset("LNPS")


def clean_text(text: str) -> str:
    spaced = SHOWN_AS_A_SPACE.sub(" ", text)
    cleaned = " ".join(REMOVED.sub("", " ".join(spaced.split())).split())
    seen = any(unicodedata.category(character)[0] in SEEN_CATEGORIES for character in cleaned)
    return cleaned if seen else ""


def clean_label(text: str | None) -> str | None:
    return clean_text(text) or None if text else None


def clean_lines(lines: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(line for line in map(clean_text, lines) if line))


OutsideLabel = Annotated[str | None, AfterValidator(clean_label)]
OutsideLines = Annotated[tuple[str, ...], AfterValidator(clean_lines)]
