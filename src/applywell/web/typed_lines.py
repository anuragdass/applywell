"""A box that takes one entry on each line, and how its refused lines are named."""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from itertools import islice
from typing import Final

from applywell.web.hidden_characters import clean_text

LINES_NAMED = 3
QUOTE_MAX_LENGTH = 40
# A quote is short, so a line of any length is not cleaned as a whole to make one.
_QUOTE_READ_LENGTH: Final = 10 * QUOTE_MAX_LENGTH
# Unicode isolates, so that right-to-left text in a quote cannot reorder the sentence around it.
_ISOLATE, _END_ISOLATE = "\u2068", "\u2069"
_LINE_END = re.compile(r"\r\n|\r|\n")


@dataclass(frozen=True)
class Line:
    number: int
    text: str = field(repr=False)


@dataclass(frozen=True)
class Problem:
    of_one: str
    of_many: str


def too_long(limit: int) -> Problem:
    return Problem(
        f"is longer than {limit} characters. Shorten it.",
        f"are longer than {limit} characters. Shorten them.",
    )


NO_LETTERS: Final = Problem(
    "has no letters. Write it in words, or delete the line.",
    "have no letters. Write them in words, or delete those lines.",
)
UNSAVEABLE: Final = Problem(
    "has a character that cannot be saved. Type the line again.",
    "have characters that cannot be saved. Type those lines again.",
)


def filled_lines(typed: str, at_most: int) -> tuple[Line, ...]:
    """The first lines that are not blank, each with its number in the box."""
    filled = (
        Line(number, text)
        for number, text in enumerate(_LINE_END.split(typed), start=1)
        if text.strip()
    )
    return tuple(islice(filled, at_most))


def lines_message(subject: str, problem: Problem, lines: Sequence[Line]) -> str:
    if len(lines) == 1:
        [line] = lines
        quote = _quote(line.text)
        aside = f", {quote}," if quote else ""
        return f"Line {line.number} of {subject}{aside} {problem.of_one}"
    return f"Lines {_named(lines)} of {subject} {problem.of_many}"


def _named(lines: Sequence[Line]) -> str:
    named = [_numbered_quote(line) for line in lines[:LINES_NAMED]]
    if len(lines) > LINES_NAMED:
        named.append(f"{len(lines) - LINES_NAMED} more")
    *first, last = named
    return f"{', '.join(first)} and {last}" if first else last


def _numbered_quote(line: Line) -> str:
    quote = _quote(line.text)
    return f"{line.number} ({quote})" if quote else str(line.number)


def _quote(typed: str) -> str | None:
    text = clean_text(typed[:_QUOTE_READ_LENGTH])
    if not text:
        return None
    if len(text) > QUOTE_MAX_LENGTH:
        text = f"{text[:QUOTE_MAX_LENGTH].rstrip()}…"
    return f"“{_ISOLATE}{text}{_END_ISOLATE}”"
