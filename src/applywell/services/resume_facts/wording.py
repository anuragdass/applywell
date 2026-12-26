"""What the words of a value say about the kind of thing it is."""

import re
from collections.abc import Iterator

from applywell.services.resume_facts.folding import fold

_SCORE_LABEL = re.compile(r"(?:c?gpa|percentage|marks|grade|score)\s*[:\-\u2013]?\s*(?=\d)", re.I)
_PARTS_OF_A_COMPANY_NAME = re.compile(
    r",(?!\s*(?:inc|llc|llp|ltd|limited|corp|co|plc|gmbh|pvt|private|s\.?a)\b)", re.I
)
_FIELD_SEPARATOR = "|"
# A line shorter than this share of the widest one had room for the next word: it did not wrap.
_FULL_LINE = 0.85
_BRACKET_PAIRS = {"(": ")", "[": "]"}
_BRACKETED_REMARK = re.compile(r"\((?!(?:\d{1,2}|[a-z]|[ivx]{1,4})\))")
_CREDENTIAL = re.compile(r"\b(?:licen[sc]ed?|certificat(?:e|ion)|certified)\b")
# National boards and their examinations, then the ways a state board is named.
_SCHOOL_BOARD = re.compile(
    r"(?:cbse|cisce|icse|isc|nios|central board of secondary education"
    r"|council for the indian school certificate examinations?"
    r"|indian certificate of secondary education|indian school certificate"
    r"|national institute of open schooling)(?: board)?"
    r"|.*\b(?:state|examination|education|secondary|pu) board"
    r"|.*\bboard of .*(?:education|examinations?)"
)
_SCHOOL_NAME = re.compile(
    r"(?:university|institute) of .+|.+ (?:academy|college|institute|school|university)"
)


def without_score_label(result: str) -> str:
    label = _SCORE_LABEL.match(result)
    return result[label.end() :] if label else result


def may_include_place(employer: str) -> bool:
    """A comma that does not introduce "Inc." and the like may introduce a place."""
    return _PARTS_OF_A_COMPANY_NAME.search(employer) is not None


def holds_several_fields(value: str) -> bool:
    return _FIELD_SEPARATOR in value


def is_school_board(value: str) -> bool:
    """A board sets a school's examinations; it is not a subject."""
    return _SCHOOL_BOARD.fullmatch(_plain_words(value)) is not None


def names_a_school(value: str) -> bool:
    """A school issues certificates; a name with a word for one, such as "license", is one."""
    words = _plain_words(value)
    return _SCHOOL_NAME.fullmatch(words) is not None and not _CREDENTIAL.search(words)


def split_list(value: str, separators: str) -> list[str]:
    """The names between the separators, unless in brackets or between the digits of a number."""
    pieces = (value[start:end].strip() for start, end in list_places(value, separators))
    return [piece for piece in pieces if piece]


def list_places(value: str, separators: str) -> Iterator[tuple[int, int]]:
    depth = start = 0
    for index, character in enumerate(value):
        if character in _BRACKET_PAIRS:
            depth += 1
        elif character in _BRACKET_PAIRS.values():
            depth = max(depth - 1, 0)
        elif depth == 0 and character in separators and not _in_a_number(value, index):
            yield start, index
            start = index + 1
    yield start, len(value)


def no_room_for_the_next_word(before: str, following: str, width: int) -> bool:
    """Whether a line that stops here may only have wrapped, in text this wide."""
    return len(f"{before} {following.split(maxsplit=1)[0]}") > _FULL_LINE * width


def opens_a_remark(line: str) -> bool:
    """ "(SSE)" goes with what stands before it; "(a)" and "(2)" open a list item."""
    return _BRACKETED_REMARK.match(line) is not None


def without_enclosing_brackets(value: str) -> str:
    """ "(SSE)" says what "SSE" says."""
    closing = _BRACKET_PAIRS.get(value[:1])
    inner = value[1:-1]
    if closing is None or not value.endswith(closing) or value[0] in inner or closing in inner:
        return value
    return inner.strip()


def _in_a_number(value: str, index: int) -> bool:
    before, after = value[index - 1 : index], value[index + 1 : index + 2]
    return value[index] == "," and before.isdigit() and after.isdigit()


def _plain_words(value: str) -> str:
    return " ".join(fold(value).replace(".", "").split())
