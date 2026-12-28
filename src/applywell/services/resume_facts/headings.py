"""The section headings a resume writes, which say what the lines under them are."""

import re
from enum import Enum, auto


class Section(Enum):
    SKILLS = auto()
    CERTIFICATIONS = auto()
    LANGUAGES = auto()
    ACHIEVEMENTS = auto()
    OTHER = auto()


_AND = r"\s*(?:&|and)\s*"
_NAMES = {
    Section.SKILLS: (
        r"(?:[\w/-]+\s+){0,2}(?:skills?|proficienc(?:y|ies)|competenc(?:y|ies))"
        rf"(?:{_AND}[\w-]+)?"
        rf"|tech(?:nical)?\s+stack|technologies|tools(?:{_AND}technologies)?"
        r"|areas\s+of\s+expertise"
    ),
    Section.CERTIFICATIONS: (
        rf"licen[sc]es(?:{_AND}certifications?)?|courses(?:{_AND}certifications?)?"
        rf"|certifications?(?:{_AND}(?:licen[sc]es|courses|training))?"
    ),
    Section.LANGUAGES: r"(?:spoken\s+)?languages(?:\s+known)?",
    # "Key achievements" and the like open the points of a job as often as a section.
    Section.ACHIEVEMENTS: (
        rf"achievements(?:{_AND}\w+)?|awards(?:{_AND}\w+)?|honou?rs(?:{_AND}\w+)?"
        rf"|publications(?:{_AND}\w+)?|patents|scholarships"
    ),
    Section.OTHER: (
        r"(?:(?:work|professional|relevant|teaching|clinical|industry)\s+)?experience"
        r"|work\s+history|employment(?:\s+history)?"
        r"|education(?:al\s+(?:background|qualifications?|details))?"
        r"|academic\s+(?:background|qualifications?|details)"
        r"|(?:(?:academic|personal|key|selected|side)\s+)?projects"
        r"|(?:(?:professional|career)\s+)?(?:summary|profile|objective)|about(?:\s+me)?"
        r"|interests|hobbies"
        r"|volunteer(?:ing)?(?:\s+experience)?|(?:extra[- ]?curricular\s+)?activities|leadership"
        r"|references|contact(?:\s+(?:details|information))?|personal\s+(?:details|information)"
        r"|declaration|links"
    ),
}
_ALONE = {section: re.compile(names, re.IGNORECASE) for section, names in _NAMES.items()}
_NUMBER_OR_MARK = re.compile(r"(?:\d{1,2}[.)]|[\u2022\u25aa\u25cf\u25e6*\u2013-])\s*")
_SPACED_LETTERS = re.compile(r"(?:[^\W\d_] ){2,}[^\W\d_]")
_BEFORE_A_LIST = re.compile(rf"(?:{_NAMES[Section.SKILLS]})\s*:\s*(?=\S)", re.IGNORECASE)
_SUBHEADING = re.compile(
    rf"(?:(?:programming\s+)?languages|frameworks?(?:{_AND}libraries)?|libraries|tools|databases"
    r"|platforms|cloud|devops|technologies|testing|web|back-?end|front-?end|data)\s*:?",
    re.IGNORECASE,
)


def heading_of(line: str) -> Section | None:
    """The section that a line by itself opens."""
    if number := _NUMBER_OR_MARK.match(line):
        line = line[number.end() :]
    line = line.rstrip(" \t:-\u2013")
    if _SPACED_LETTERS.fullmatch(line):
        line = line.replace(" ", "")
    if not line or line[0].islower():
        return None
    return next((section for section, names in _ALONE.items() if names.fullmatch(line)), None)


def is_skills_subheading(line: str) -> bool:
    return _SUBHEADING.fullmatch(line) is not None


def skills_on_the_line(line: str) -> int | None:
    """Where the list starts on a line that is headed as skills and goes on."""
    number = _NUMBER_OR_MARK.match(line)
    found = _BEFORE_A_LIST.match(line, number.end() if number else 0)
    return found.end() if found else None
