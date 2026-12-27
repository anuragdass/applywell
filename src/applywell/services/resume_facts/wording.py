"""What the words of a value say about the kind of thing it is."""

import re

from applywell.services.comparable_text import fold
from applywell.services.listed_names import BRACKET_PAIRS

_SCORE_LABEL = re.compile(r"(?:c?gpa|percentage|marks|grade|score)\s*[:\-\u2013]?\s*(?=\d)", re.I)
_PARTS_OF_A_COMPANY_NAME = re.compile(
    r",(?!\s*(?:inc|llc|llp|ltd|limited|corp|co|plc|gmbh|pvt|private|s\.?a)\b)", re.I
)
_FIELD_SEPARATOR = "|"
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


def without_enclosing_brackets(value: str) -> str:
    """ "(SSE)" says what "SSE" says."""
    closing = BRACKET_PAIRS.get(value[:1])
    inner = value[1:-1]
    if closing is None or not value.endswith(closing) or value[0] in inner or closing in inner:
        return value
    return inner.strip()


def _plain_words(value: str) -> str:
    return " ".join(fold(value).replace(".", "").split())
