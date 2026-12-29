"""For how long the words of an answer stay true: whether they name a day or a state that passes."""

import calendar
import re
from collections.abc import Collection, Sequence
from enum import IntEnum
from typing import Final

from applywell.schemas.application_answers import RestsOn
from applywell.schemas.profile import ConfirmedFact
from applywell.services.application_answers.kept_with_facts import Basis, names_in_the_profile
from applywell.services.application_answers.plain_answers import is_plain
from applywell.services.application_answers.wording import plain_words


class Holds(IntEnum):
    """The shortest first."""

    UNTIL_IT_PASSES = 0
    FOR_AN_UNKNOWN_TIME = 1
    AS_LONG_AS_THE_PROFILE = 2


# A name may be Till or Coming.
_NEVER_PASSES: Final[frozenset[RestsOn]] = frozenset(("name", "link"))
# Of these, people also name states without any day.
_NAMES_STATES: Final[frozenset[RestsOn]] = frozenset(
    ("notice", "certificate", "permission", "situation")
)
_MONTHS: Final = "|".join(
    name for name in (*calendar.month_name, *calendar.month_abbr, "sept") if name not in ("", "May")
)
_WEEKDAYS: Final = "|".join(calendar.day_name)
_LENGTH: Final = r"(?:day|week|month|year)s?"
_SPAN: Final = (
    rf"(?:day|week|month|quarter|year|semester|term|summer|winter|spring|autumn|fall|{_MONTHS}"
    rf"|{_WEEKDAYS})"
)
_COUNT: Final = (
    r"(?:\d+|an?|the|about|around|few|couple|of|several|one|two|three|four"
    r"|five|six|seven|eight|nine|ten|twelve)"
)
_ORDINAL: Final = r"\d{1,2}(?:st|nd|rd|th)(?! (?:class|grade|degree))"
_BEFORE_A_DAY: Final = r"(?:from|by|before|after|on|in|as of|until|till|starting)"
_LASTS: Final = re.compile(
    r"\b(?:(?:after|once|when|from|upon|on|of) (?:(?:the|an|your|my|i|i am|we) )?"
    r"(?:(?:job )?offer|accept(?:ance|ing|ed)?|hired?|selection|selected|join(?:ing)?|resign(?:ing"
    r"|ation)?|giving (?:my )?notice|signing|confirmation)"
    r"|(?:when|once|if|as) (?:needed|required|necessary|requested|asked)"
    r"|once an?|available now|after hours|24/7|as soon as possible)\b",
    re.IGNORECASE,
)
_SINCE_A_YEAR: Final = re.compile(r"\bsince (?:\w+ )?(?:19|20)\d\d\b", re.IGNORECASE)
_NAMES_A_TIME: Final = re.compile(
    rf"\b(?:(?:next|this|coming) {_SPAN}|soon|shortly|until|tomorrow|from now|relocating"
    r"|moving (?:to|from|out|back)|leaving (?:in|on|my|for|the)|about to|going to|pursuing"
    r"|graduating|final (?:year|semester|term)|expir\w+|in progress"
    rf"|end of (?:the |this |next |my )?(?:{_SPAN}|notice|contract)"
    rf"|in (?:{_COUNT} )+{_LENGTH}|{_LENGTH} (?:left|remaining|ago|to go)"
    rf"|{_BEFORE_A_DAY} (?:the )?(?:{_ORDINAL}|\d{{1,2}}/\d"
    rf"|(?:{_ORDINAL} |\d{{1,2}}\.? )?(?:{_MONTHS}|{_WEEKDAYS}|May)\b(?!,? ?(?:19|20)\d\d)))\b",
    re.IGNORECASE,
)
_NAMES_A_STATE: Final = re.compile(
    r"\b(?:today|tonight|upcoming|coming|pending|ongoing|yet|renew\w*|ends|ending|leaving"
    r"|awaiting|scheduled|booked|enrolled|(?:right|for|as of) now|not now(?! or)"
    r"|(?:in|under) (?:process|review)|start(?:s|ing)?(?: \w+)? (?:on|in|from)"
    r"|(?:waiting|applied|registered|preparing|studying) for|working towards?"
    r"|training|planning|taking|resigned|remaining|more days|running|runs out|filed|grace"
    r"|(?:serving|in|on) (?:\w+ )*notice|on (?:\w+ )?(?:leave|bench|probation)"
    r"|last (?:working )?day|lwd|eom|q[1-4]|(?:month|year)(?:.?s)? end|weekend"
    rf"|{_ORDINAL}|{_MONTHS}|{_WEEKDAYS}|after|once|when|mid|summer|winter|autumn|christmas"
    r"|new year|diwali|easter|holidays|(?:19|20)\d\d|\d{1,2}/\d+|\d{1,2}-\d{1,2}-\d+"
    rf"|\d{{1,2}}\.(?!5\b)\d{{1,2}}(?!\d|\+? ?(?:{_LENGTH}|yrs?)\b)"
    rf"|(?:by|since|before) (?:the )?\d+|from (?:the )?\d+(?! ?(?:to|-|{_LENGTH}))"
    # "May" is far more often no month.
    r"|(?:early|late|available|free|\d) may|may \d+)\b|^\W*may\W*$",
    re.IGNORECASE,
)
# As in "Next Day Air" and "End of Year Accountant".
_IN_THE_NAME_OF_A_JOB: Final = re.compile(
    rf"\b(?=(?-i:[A-Z]))(?:tomorrow|(?:next|this|coming) {_SPAN}|end of (?:the )?{_SPAN}"
    rf"|final (?:year|semester|term))(?=\.\w| (?-i:[A-Z]))",
    re.IGNORECASE,
)


def how_long_it_holds(said: str, basis: Basis, facts: Sequence[ConfirmedFact]) -> Holds:
    part = basis.part
    if part in _NEVER_PASSES:
        return Holds.AS_LONG_AS_THE_PROFILE
    # Everybody comes of age.
    if part == "age":
        of_age = plain_words(said).startswith("yes")
        return Holds.AS_LONG_AS_THE_PROFILE if of_age else Holds.UNTIL_IT_PASSES
    itself = _LASTS.sub(" ", said)
    # Whoever studies since a year has not finished.
    if part != "study":
        itself = _SINCE_A_YEAR.sub(" ", itself)
    beside_names = _without(names_in_the_profile(basis, facts), itself)
    if part == "job":
        beside_names = _IN_THE_NAME_OF_A_JOB.sub(" ", beside_names)
    if names_a_time(beside_names) or (part in _NAMES_STATES and _NAMES_A_STATE.search(itself)):
        return Holds.UNTIL_IT_PASSES
    lasts = is_plain(itself, basis, facts)
    return Holds.AS_LONG_AS_THE_PROFILE if lasts else Holds.FOR_AN_UNKNOWN_TIME


def _without(names: Collection[str], said: str) -> str:
    """The names are in plain words, and what was said is not."""
    if not names:
        return said
    longest_first = sorted(names, key=len, reverse=True)
    written = (r"[\W_]+".join(map(_with_apostrophes, name.split())) for name in longest_first)
    return re.sub(rf"\b(?:{'|'.join(written)})\b", " ", said, flags=re.IGNORECASE)


def _with_apostrophes(word: str) -> str:
    return "['`\u2019]?".join(map(re.escape, word))


def names_a_time(said: str) -> bool:
    return _NAMES_A_TIME.search(said) is not None
