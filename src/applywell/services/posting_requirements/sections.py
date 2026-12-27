"""Which part of a posting a line stands in, by its headings, and which lines are worth reading."""

import re
from collections.abc import Sequence
from typing import Literal

from applywell.services.experience_text import BULLET, KEEPS_THE_SECTION, section_of
from applywell.services.experience_vocabulary import WISHED

type Section = Literal["must", "nice", "used", "not_asked"] | None

_HEADING_LENGTH = 70
_PLAIN_HEADING_WORDS = 6

_NOT_ASKED = re.compile(
    r"(?:(?:our )?(?:perks?|benefits?)(?: (?:and|&) \w+)?|.*\bwhat we(?:'ll| will)? offer\b.*|"
    r"(?:we|what we) offer|what you(?:'ll| will) get|what(?:'s| is) in it for you|"
    r"why (?!you\b)[\w.' ]+|total rewards\b.*|"
    r"about (?!you\b|.*\b(?:role|job|position|candidate|opportunity)\b).*|who we are|"
    r"our (?:story|mission|values|culture|company|customers|products?|commitment)\b.*|"
    r".*\blife at\b.*|.*\bequal (?:opportunity|employment)\b.*|eeo\b.*|diversity\b.*|"
    r"how to apply|.*\b(?:pay|salary) (?:range|transparency)\b.*|"
    r"(?:annual |base )+(?:salary|pay)\b.*|"
    r"(?:the |our )?(?:interview|hiring|application|recruitment|selection) process|"
    r"interviewing\b.*|compensation\b.*|salary|.*\bprivacy\b.*|disclaimer)\s*[:?!]?"
)
_DUTIES = re.compile(
    r"\b(?:responsibilit(?:y|ies)|duties|what you(?:'ll| will)(?: be)?(?: get to)? "
    r"(?:do(?:ing)?|own|work(?:ing)? on)|key tasks|day[ -]to[ -]day|(?:your|the) impact|"
    r"impact you(?:'ll| will)|your mission|in this (?:role|position),? you(?:'ll| will| can)|"
    r"essential functions|key accountabilities|(?:your|a) (?:typical )?day|day in the life)\b|"
    r"^you(?:'ll| will)$"
)
# Said of the whole list under it, whatever else the heading says.
_WISHING_HEADING = re.compile(rf"{WISHED}|\b(?:make you shine|(?:might|may) also)\b")
_INSISTING_HEADING = re.compile(r"\b(?:mandatory|must)\b")
# "Required and preferred qualifications" heads both kinds.
_ALL_INSISTED = re.compile(r"(?<!not )\b(?:mandatory|must|required|minimum|essential)\b")
_NOTHING_ASKED = re.compile(
    r"\b(?:need not|don't need|do not (?:need|require)|don't require|not (?:required|needed)|"
    r"you(?:'ll| will| can) learn)\b"
)

_LEADS_INTO = re.compile(r"\b(?:with|in|for|of|on|if)$")

# Words that speak of the applicant, even in a part that is otherwise about something else.
SPEAKS_OF_THE_APPLICANT = re.compile(
    r"\b(?:must|required|requires?|you need|you (?:have|bring)|we(?:'re| are) looking for|"
    r"ideal candidates?|years of\b.{0,40}\bexperience|eligib\w+|authori[sz]\w+|"
    r"right to work|visa|licen[cs]\w+)\b"
)


def _named_by(heading: str) -> Section:
    named: Section = None
    if _NOT_ASKED.fullmatch(heading):
        named = "not_asked"
    elif _WISHING_HEADING.search(heading) and not _ALL_INSISTED.search(heading):
        named = "nice"
    elif _NOTHING_ASKED.search(heading):
        named = "not_asked"
    elif _DUTIES.search(heading):
        named = "used"
    elif _INSISTING_HEADING.search(heading):
        named = "must"
    else:
        match section_of(heading):
            case "required":
                named = "must"
            case "preferred":
                named = "nice"
    return named


def label_of(line: str) -> Section:
    """What "Nice to have: Rust" says of its own line."""
    label, colon, rest = line.partition(":")
    if not colon or not rest.strip() or len(label) > _HEADING_LENGTH:
        return None
    return _named_by(_bare(label))


def _bare(line: str) -> str:
    return BULLET.sub("", line.strip().lower().replace("\u2019", "'"), count=1).strip(" *#_")


def _heading(
    line: str, *, after_a_gap: bool, under_a_heading: bool = False
) -> tuple[bool, Section]:
    """Whether a line opens a part, and which."""
    written = line.strip()
    bulleted = BULLET.match(written) is not None
    if not written or len(written) > _HEADING_LENGTH or written[-1] in ".!;,":
        return False, None
    # Two sentences on a line head nothing.
    if ". " in written:
        return False, None
    bare = _bare(written)
    ends_open = written.endswith(":")
    plain = written.lstrip("*#_ ")[:1].isupper() and len(written.split()) <= _PLAIN_HEADING_WORDS
    section = _named_by(bare.rstrip(" :"))
    if bulleted:
        return ends_open and section is not None, section
    # "Skills:" under "Nice to have" is part of it; after a list it starts one of its own.
    if KEEPS_THE_SECTION.fullmatch(bare):
        return (False, None) if under_a_heading else (True, section or "must")
    if section is not None:
        # "Plus points if you have worked with" announces the list under it, however long.
        announces = section == "nice" and _LEADS_INTO.search(bare) is not None
        return ends_open or plain or after_a_gap or announces, section
    return ends_open or (plain and after_a_gap), None


def opens_a_part(line: str) -> bool:
    return _heading(line, after_a_gap=True)[0]


def _starts_a_paragraph(line: str) -> bool:
    flush = bool(line.strip()) and not line[:1].isspace()
    return flush and not KEEPS_THE_SECTION.fullmatch(_bare(line))


def sections_of(lines: Sequence[str]) -> list[Section]:
    """A heading line stands in the part it opens."""
    found: list[Section] = []
    current: Section = None
    # A bulleted heading holds only the lines indented under it.
    outer: tuple[int, Section] | None = None
    nested = False
    after_a_gap = True
    listed = False
    under_a_heading = False
    for line in lines:
        indent = len(line) - len(line.lstrip())
        if outer and line.strip():
            if indent > outer[0]:
                nested = True
            elif nested:
                current, outer, nested = outer[1], None, False
        opens, section = _heading(line, after_a_gap=after_a_gap, under_a_heading=under_a_heading)
        if line.strip():
            under_a_heading = opens
        bulleted = BULLET.match(line.strip()) is not None
        if opens:
            outer, nested = ((indent, current) if bulleted else None), False
            current, listed = section, False
        elif bulleted:
            listed = True
        # A paragraph after a list is no longer what the heading of the list announced.
        elif listed and after_a_gap and _starts_a_paragraph(line):
            current, listed = None, False
        found.append(current)
        after_a_gap = not line.strip()
    return found


def lines_worth_reading(
    lines: Sequence[str], sections: Sequence[Section], *, headed_only: bool
) -> tuple[int, ...]:
    """Numbers, counted from 1. `headed_only` keeps only what stands under a list of the job."""
    kept: list[int] = []
    for number, (line, section) in enumerate(zip(lines, sections, strict=True), 1):
        if not line.strip():
            continue
        if headed_only and number > 1 and section not in ("must", "nice", "used"):
            continue
        if section == "not_asked" and not SPEAKS_OF_THE_APPLICANT.search(line.lower()):
            continue
        kept.append(number)
    return tuple(kept)
