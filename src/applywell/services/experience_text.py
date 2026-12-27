"""Where a post speaks of years: the sentence around a mention and the section it stands in.

Every search runs forwards once or inside a window of bounded size, so that the work grows with the
length of the post and no more.
"""

import re
from bisect import bisect_left
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from applywell.schemas.experience import EVIDENCE_LENGTH

type Section = Literal["required", "preferred", "doubtful"] | None

_SAME_LENGTH = str.maketrans(
    {
        **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d", "-"),
        **dict.fromkeys("\u00a0\u2007\u2009\u200a\u200b\u202f\t\r", " "),
        **dict.fromkeys("\u2018\u2019\u2032", "'"),
        "\uff0b": "+",
        "\u0130": "I",
    }
)

_REACH = 240

_BOUNDARY = re.compile(
    r"\n|[\u2022\u25cf\u25aa\u25e6\u2023]|"
    r"(?<=[.!?])(?<!yrs\.)(?<!yr\.)(?<!exp\.)(?<!min\.)(?<!max\.)(?<!e\.g\.)(?<!i\.e\.) +"
)

_LINE = re.compile(r"[^\n]+")

BULLET = re.compile(r"\s*(?:[-*\u2022\u25cf\u25aa\u25e6\u2023]|\d{1,2}[.)])\s+")

_LABELLED_EXPERIENCE = re.compile(
    r"\s*(?:[-*\u2022]\s*)?(?:(?:total|overall|relevant|work|minimum|min)\.?\s+)?"
    r"(?:experience|exp)\b[^:\n-]{0,20}[:-]"
)

_HEADING_LENGTH = 70

_PLAIN_HEADING_WORDS = 6

GIVEN = re.compile(
    r"\b(?:access|gain|earn|get|receive|enjoy|offer|learn|chance|opportunity|perks|benefits)\b"
)

_PREFERRED_HEADING = re.compile(
    r"\b(?:nice[ -]to[ -]haves?|good[ -]to[ -]haves?|preferred|bonus|desirable|desired|pluses|"
    r"plus points|extra credit|even better|stand out|great if|advantageous|may also)\b"
)

_PREFERRED_HEADING_FORM = re.compile(
    r"(?!.*(?<!not )\b(?:required|must|minimum|basic|mandatory|essential)\b)"
    r"(?!.*(?<!preferred )(?<!desired )(?<!additional )(?<!bonus )\brequirements?\b)"
    r"(?:(?:preferred|desired|desirable|bonus|nice|good|great|even|better|stand|out|pluses|plus|"
    r"points|extra|credit|advantageous|qualifications?|skills?|experience|requirements?|criteria|"
    r"attributes|to|haves?|if|you(?:'ve|'ll)?|also|may|might|bring|got|are|can|will|it'?s?|is|be|"
    r"would|a|an|the|our|other|additional|some|not|required|but|and|strong|ideal|"
    r"candidates?|applicants?|these|those|what|which|makes?|sets?|apart|your|following|below|"
    r"we'd|love|like|see)\b[\s,&/():?!*-]*)+"
)

_ALSO_NAMES_WHAT_IS_ASKED = re.compile(
    r"\b(?:desired|desirable|preferred (?:candidates?|applicants?))\b"
)

INSISTS = r"required|requires?|must|mandatory|essential|compulsory|necessary"

INSISTED = re.compile(rf"(?<!not )(?<!not strictly )\b(?:{INSISTS}|minimum|min|at least)\b")

_UNSURE_HEADING = re.compile(r"\bthrive\b[^:]*\bif\b|\bshould apply\b")

_REQUIRED_HEADING = re.compile(
    r"\b(?:requirements?|required|qualifications?|must[ -]haves?|eligibility|about you|"
    r"who you (?:are|might be)|candidate profile|ideal (?:candidate|person)|"
    r"your (?:experience|profile|background|expertise|skills)|skills (?:and|&) experience|"
    r"(?:might|may) be a (?:(?:good|great|strong) )?(?:fit|match))\b|"
    r"^essentials?(?: (?:criteria|skills|experience))?:?$"
)

_CALLS_FOR = re.compile(
    r"\b(?:you|candidates?|ideal|someone|skills)\b.*\b(?:have|has|bring|need)\b|"
    r"\b(?:have|has|bring|need)\b.*\b(?:you|candidates?|ideal|someone|skills)\b|"
    r"\b(?:we|we're|we'll|role|position|job)\b.*\b(?:requires?|needs?|expect|look(?:ing)? for|"
    r"after)\b"
)

_KEEPS_THE_SECTION = re.compile(
    r"(?:(?:work|professional|relevant|technical|key|core)\s+)?"
    r"(?:experience|education|skills?|certifications?|licen[cs]es?)(?:\s+required)?\s*:?"
)


@dataclass(frozen=True, slots=True)
class Sentence:
    start: int
    end: int


def _section_of(heading: str) -> Section:
    if _PREFERRED_HEADING.search(heading):
        if not _PREFERRED_HEADING_FORM.fullmatch(heading):
            return None
        unsure = heading == "bonus" or _ALSO_NAMES_WHAT_IS_ASKED.search(heading)
        return "doubtful" if unsure else "preferred"
    if _UNSURE_HEADING.search(heading):
        return None
    if _REQUIRED_HEADING.search(heading):
        return "required"
    return "required" if _CALLS_FOR.search(heading) and not GIVEN.search(heading) else None


def _states_a_preference(line: str) -> bool:
    """A line that wishes for one thing and heads nothing."""
    return bool(
        _PREFERRED_HEADING.search(line)
        and not _PREFERRED_HEADING_FORM.fullmatch(line)
        and not _REQUIRED_HEADING.search(line)
        and not line.endswith(":")
    )


class PostText:
    def __init__(self, written: str) -> None:
        self.written = written
        self.low = written.translate(_SAME_LENGTH).lower()
        self._bullets = tuple(
            line.start() for line in _LINE.finditer(self.low) if BULLET.match(line[0])
        )
        headings = tuple(self._read_headings())
        self._heading_ends = tuple(end for end, _ in headings)
        self._sections = tuple(section for _, section in headings)
        self._states_requirements = "required" in self._sections or bool(INSISTED.search(self.low))

    def sentence_around(self, start: int, end: int) -> Sentence:
        first = max(start - _REACH, 0)
        for found in _BOUNDARY.finditer(self.low, first, start):
            first = found.end()
        closing = _BOUNDARY.search(self.low, end, end + _REACH)
        return Sentence(first, closing.start() if closing else min(end + _REACH, len(self.low)))

    def section_at(self, position: int, sentence: Sentence) -> Section:
        """The section a sentence opens with, as in "Must haves: ...", or else the one above."""
        colon = self.low.find(
            ":", sentence.start, min(sentence.start + _HEADING_LENGTH, sentence.end)
        )
        named = _section_of(self.low[sentence.start : colon]) if colon >= 0 else None
        if named is None:
            above = bisect_left(self._heading_ends, position)
            named = self._sections[above - 1] if above else None
            if named == "preferred" and not self._is_listed_under(
                self._heading_ends[above - 1], position
            ):
                return "doubtful"
        if named == "preferred" and not self._states_requirements:
            return "doubtful"
        return named

    def _is_listed_under(self, heading_end: int, position: int) -> bool:
        """Whether a line is proven to be part of the list that a heading opens."""
        line = self.low.rfind("\n", 0, position) + 1
        if _LABELLED_EXPERIENCE.match(self.low, line, position):
            return False
        if BULLET.match(self.low, line, position + 1):
            return True
        first = bisect_left(self._bullets, heading_end)
        return first == len(self._bullets) or self._bullets[first] >= line

    def _read_headings(self) -> Iterator[tuple[int, Section]]:
        section_above: Section = None
        above_end = 0
        for line in _LINE.finditer(self.low):
            if line.end() - line.start() > _HEADING_LENGTH:
                continue
            text = line[0].strip()
            if not text or BULLET.match(text) or text[-1] in ".!,;" or text == "or":
                continue
            if any(map(str.isdigit, text)):
                continue
            section = _section_of(text)
            if text == "bonus" and self._opens_a_bulleted_list(line.end()):
                section = "preferred"
            if _KEEPS_THE_SECTION.fullmatch(text):
                if (
                    section_above in ("preferred", "doubtful")
                    and self.low[above_end : line.start()].strip()
                ):
                    section_above = None
                    yield line.end(), None
                continue
            if _states_a_preference(text):
                continue
            if (
                section
                or _UNSURE_HEADING.search(text)
                or self._looks_like_a_heading(text, line.start())
            ):
                section_above, above_end = section, line.end()
                yield line.end(), section

    def _opens_a_bulleted_list(self, heading_end: int) -> bool:
        first = bisect_left(self._bullets, heading_end)
        return (
            first < len(self._bullets) and not self.low[heading_end : self._bullets[first]].strip()
        )

    def _looks_like_a_heading(self, text: str, start: int) -> bool:
        written = self.written[start : start + _HEADING_LENGTH].lstrip()
        return text.endswith(":") or (
            written[:1].isupper()
            and not text.endswith("?")
            and len(text.split()) <= _PLAIN_HEADING_WORDS
        )


_EVIDENCE_LEAD = 80


def quoted(post: PostText, span: tuple[int, int], sentence: Sentence) -> str:
    first, last = span
    start, end = sentence.start, sentence.end
    if end - start > EVIDENCE_LENGTH:
        if first - start > _EVIDENCE_LEAD:
            cut = post.low.find(" ", first - _EVIDENCE_LEAD, first)
            start = first - _EVIDENCE_LEAD if cut < 0 else cut + 1
        if end - start > EVIDENCE_LENGTH:
            limit = start + EVIDENCE_LENGTH
            cut = post.low.rfind(" ", last, limit)
            end = limit if cut < 0 else cut
    words = post.written[start:end].strip()
    return words.removeprefix("- ").removeprefix("* ").strip()
