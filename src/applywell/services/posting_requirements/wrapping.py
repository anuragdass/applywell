"""Joins the lines of one wrapped sentence, so that it can be proven and shown whole."""

import re
from collections.abc import Sequence
from itertools import groupby

from applywell.services.experience_text import BULLET
from applywell.services.posting_requirements.sections import opens_a_part
from applywell.services.quoting.text_index import no_room_for_the_next_word, wraps

_ENDS_A_LINE_OF_ITS_OWN = (".", "!", "?", ":")
_LABELLED = re.compile(r"\s*[A-Z][\w /]{0,30}:")
_SENTENCE_ENDS_WITHIN = re.compile(r"[a-z]{2}[.!?] +[A-Z]")
# Shorter lines than these are items of a list, or headings.
_SHORTEST_WRAPPED_LINE = 40
_NARROWEST_PROSE = 60


def unwrapped(text: str) -> str:
    """The same text, position for position, with the breaks inside a sentence made spaces."""
    lines = text.split("\n")
    joined = [False] * len(lines)
    for _, run in groupby(range(len(lines)), key=lambda number: bool(lines[number].strip())):
        numbers = list(run)
        block = [lines[number] for number in numbers]
        width = max(map(len, block))
        # A hard-wrapped paragraph ends sentences in the middle of its lines; a list does not.
        prose = width >= _NARROWEST_PROSE and any(map(_SENTENCE_ENDS_WITHIN.search, block))
        for number in numbers[:-1]:
            joined[number] = _goes_on(lines, number, width if prose else None)
    return "".join(
        line + (" " if is_joined else "\n") for line, is_joined in zip(lines, joined, strict=True)
    ).removesuffix("\n")


def _goes_on(lines: Sequence[str], number: int, prose_width: int | None) -> bool:
    line, following = lines[number].rstrip(), lines[number + 1]
    if not line.strip() or not following.strip():
        return False
    ends_here = line.endswith(_ENDS_A_LINE_OF_ITS_OWN)
    if (
        ends_here
        or BULLET.match(following)
        or _LABELLED.match(following)
        or opens_a_part(following)
    ):
        return False
    # A sentence that began part way along the line has not ended with it.
    if line.endswith(",") or (
        len(line) >= _SHORTEST_WRAPPED_LINE and _SENTENCE_ENDS_WITHIN.search(line)
    ):
        return True
    if len(line) < _NARROWEST_PROSE and opens_a_part(line):
        return False
    if wraps(line, following):
        return len(line) >= _SHORTEST_WRAPPED_LINE or not following.lstrip()[0].islower()
    return prose_width is not None and no_room_for_the_next_word(line, following, prose_width)
