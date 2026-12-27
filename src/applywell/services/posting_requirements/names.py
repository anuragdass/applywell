"""The form of a proven name, and what is no name of anything a person could have."""

import re

from applywell.services.comparable_text import comparison_key
from applywell.services.experience_figures import NUMBER
from applywell.services.experience_text import BULLET, INSISTS

# Words before a name that never change what is named.
_FILLER = re.compile(
    rf"(?:(?i:a|an|the|some)|(?i:ability to|knowledge of|exposure to|familiarity with|"
    rf"proficiency in|understanding of|experience (?:with|in|of))|"
    rf"(?i:{NUMBER}(?:\s*(?:-|to)\s*{NUMBER})?\+?\s*years?'?(?: of| in)?)|"
    # "Good Manufacturing Practice" is a name; "good arithmetic" is not.
    rf"(?i:good|strong|solid|excellent|great|proven)(?=\s+[a-z]))\s+"
)
# Header fields that say something of the job and nothing of the applicant.
_JOB_FACT = re.compile(
    r"\W*(?:(?:job|work) )?(?:location|notice period|salary|ctc|compensation|type|mode|title)|"
    r"\W*(?:employment type|department|industry|designation|openings|vacancies)",
    re.IGNORECASE,
)
_INSISTS = re.compile(rf"\b(?:{INSISTS})\b")
_VAGUE = re.compile(
    r"(?:a )?(?:similar|other|related|comparable)"
    r"(?: (?:tools?|software|systems?|platforms?|technolog(?:y|ies)|languages?|fields?|"
    r"disciplines?|subjects?|trades?|professions?|industr(?:y|ies)|areas?|degrees?|"
    r"qualifications?|certifications?|roles?))?|equivalent|etc\.?|higher|above|more|older|better|"
    r"(?:eligib\w+|able|ability|willing\w*) .*\bone",
    re.IGNORECASE,
)
_NO_THING = frozenset(
    {"experience", "experiences", "work experience", "total experience", "relevant experience"}
    | {"skill", "skills", "knowledge", "background", "qualification", "qualifications", "ability"}
    | {"years", "work", "role", "job", "team", "teams", "tasks", "duties", "meetings", "mentor"}
    | {"incident", "incidents", "customers", "clients", "shifts"}
    | {"of", "or", "and", "requirements", "requirement"}
)
_SENIORITY = re.compile(r"\b(?:senior|junior|lead|staff|principal|trainee|sr\.?|jr\.?)\s+")
_EXAMPLES_FOLLOW = re.compile(
    r"\s*[,(:]?\s*(?:such as|e\.g\.,?|for example,?|for instance,?|like)"
    r"\s*(?:a |an |the )?",
    re.IGNORECASE,
)


def trimmed(text: str, start: int, end: int) -> tuple[int, int]:
    """The place of the name, without its filler."""
    while found := BULLET.match(text, start, end) or _FILLER.match(text, start, end):
        start = found.end()
    if text[start:end].endswith(")") and "(" not in text[start:end]:
        end -= 1
    return start, end


def is_vague(name: str) -> bool:
    """ "Similar tools" and "higher" say that more is accepted, and name none of it."""
    return _VAGUE.fullmatch(name) is not None


def is_a_fact_of_the_job(line: str, sentence: str) -> bool:
    """ "Location: Pune" and "Notice period: 30 days preferred" ask nothing of a person's skills."""
    label, colon, _ = line.partition(":")
    return bool(colon and _JOB_FACT.fullmatch(label)) and not _INSISTS.search(sentence.lower())


def is_no_thing(name: str, title: str) -> bool:
    """A word that is in every posting, or the job's own title."""
    low = " ".join(name.lower().split())
    own = comparison_key(_SENIORITY.sub("", title.lower()))
    # "3+" has no letter in it and names nothing.
    if not any(map(str.isalpha, name)):
        return True
    return low in _NO_THING or comparison_key(name) in (comparison_key(title), own)


def is_general_word(text: str, end: int, next_start: int) -> bool:
    """The "CRM" of "a CRM such as Salesforce": the examples after it say what is meant."""
    return _EXAMPLES_FOLLOW.fullmatch(text, end, next_start) is not None
