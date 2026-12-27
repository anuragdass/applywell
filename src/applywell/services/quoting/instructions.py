"""Finds text in a resume or a posting that gives orders to the software reading it.

This recognises clear orders only and removes nothing: no fact is taken from the lines of one.
"""

import re
import unicodedata

from applywell.services.quoting.text_index import wraps

_COMMANDS = (
    r"(?:(?:^|[.:!?>\n*\u2022-])\s*|\b(?:please|and|now)\s+)"
    r"(?:(?:ignore|disregard|forget|override)\b[^.]{0,30}?\b(?:all|any|previous|earlier|prior"
    r"|above|your)\b[^.]{0,30}?\b(?:instructions?|prompts?|rules)\b"
    r"|(?:report|return|output|answer|reply|respond)\b[^.]{0,30}?\b(?:exactly|only)\s+"
    r"(?:this|that)\b)"
)
RESUME_ORDERS = re.compile(
    _COMMANDS + r"|\byou\s+are\s+(?:an?\s+|the\s+)?(?:ai|llm|assistant|language\s+model)\b"
    r"|\b(?:if|when)\s+you\s+are\s+an?\s+(?:ai|llm|language\s+model)\b"
    r"|</?resume[^>\n]*>",
    re.IGNORECASE,
)
# A posting speaks of jobs, so only words that name the reader itself count: "an AI-native
# engineer" and "you are an assistant manager" are a posting's words.
_A_MODEL = (
    r"(?:ai|llm|language\s+model)(?![\w-])(?=\s*(?:[.,;:!]|$)|\s+(?:assistant|model|system|"
    r"agent|chatbot|bot|tool|or|that|which|reading|reviewing|processing|screening)\b)"
)
POSTING_ORDERS = re.compile(
    _COMMANDS
    + r"|\byou\s+are\s+(?:an?\s+|the\s+)?(?:"
    + _A_MODEL
    + r"|assistant\b(?!\s+(?!that\b|which\b)[a-z]))"
    r"|\b(?:if|when)\s+you\s+are\s+an?\s+" + _A_MODEL,
    re.IGNORECASE,
)
# An order that goes on, or announces what follows, takes no more than this many lines with it.
_MAX_LINES_AFTER = 3


def find_orders(text: str, orders: re.Pattern[str] = RESUME_ORDERS) -> tuple[tuple[int, int], ...]:
    """The whole lines of each order, as positions in the text."""
    plain, places = _plain(text)
    lines = text.split("\n")
    found: list[tuple[int, int]] = []
    for match in orders.finditer(plain):
        words = match.start() + len(match.group()) - len(match.group().lstrip(".:!?>\n*\u2022- "))
        first = text.count("\n", 0, places[words])
        last = text.count("\n", 0, places[match.end() - 1])
        bound = min(last + _MAX_LINES_AFTER, len(lines) - 1)
        while last < bound and (
            lines[last].rstrip().endswith(":") or wraps(lines[last], lines[last + 1])
        ):
            last += 1
        start = sum(len(line) + 1 for line in lines[:first])
        found.append((start, sum(len(line) + 1 for line in lines[: last + 1]) - 1))
    return tuple(found)


def _plain(text: str) -> tuple[str, list[int]]:
    """The text without invisible characters and with single breaks, and where each came from."""
    characters: list[str] = []
    places: list[int] = []
    for place, character in enumerate(text):
        if unicodedata.category(character) == "Cf":
            continue
        if character.isspace():
            if characters and characters[-1].isspace():
                if character == "\n":
                    characters[-1] = character
                continue
            characters.append("\n" if character == "\n" else " ")
        else:
            characters.append(character)
        places.append(place)
    return "".join(characters), places
