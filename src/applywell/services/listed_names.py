"""Names that are written after one another in a line, as skills are."""

from collections.abc import Iterator
from typing import Final

BRACKET_PAIRS: Final = {"(": ")", "[": "]"}


def split_list(value: str, separators: str) -> list[str]:
    """The names between the separators, unless in brackets or between the digits of a number."""
    pieces = (value[start:end].strip() for start, end in list_places(value, separators))
    return [piece for piece in pieces if piece]


def list_places(value: str, separators: str) -> Iterator[tuple[int, int]]:
    depth = start = 0
    for index, character in enumerate(value):
        if character in BRACKET_PAIRS:
            depth += 1
        elif character in BRACKET_PAIRS.values():
            depth = max(depth - 1, 0)
        elif depth == 0 and character in separators and not _in_a_number(value, index):
            yield start, index
            start = index + 1
    yield start, len(value)


def _in_a_number(value: str, index: int) -> bool:
    before, after = value[index - 1 : index], value[index + 1 : index + 2]
    return value[index] == "," and before.isdigit() and after.isdigit()
