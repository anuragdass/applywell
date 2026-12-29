"""For how long the words of an answer stay true: whether they name a day or a state that passes."""

import calendar
import re
import tomllib
from collections.abc import Mapping
from enum import IntEnum
from functools import cache
from importlib.resources import files
from typing import Final

from pydantic import TypeAdapter

from applywell.schemas.application_answers import RestsOn
from applywell.services.application_answers.wording import plain_words


class Holds(IntEnum):
    """The shortest first."""

    UNTIL_IT_PASSES = 0
    FOR_AN_UNKNOWN_TIME = 1
    AS_LONG_AS_THE_PROFILE = 2


_LISTED: Final = TypeAdapter(Mapping[RestsOn, frozenset[str]])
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
    r"|since (?:\w+ )?(?:19|20)\d\d|once an?|available now|after hours|24/7)\b",
    re.IGNORECASE,
)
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
# Beside a place they say more than where somebody lives.
_MORE_THAN_A_PLACE: Final = re.compile(
    r"\b(?:in|for|at|but|then|from|to|now|currently|temporar\w+|travel\w*|staying|visiting)\b",
    re.IGNORECASE,
)


def how_long_it_holds(said: str, part: RestsOn) -> Holds:
    """Where people describe passing states in ever new words, only plain answers are trusted."""
    if part in _NEVER_PASSES:
        return Holds.AS_LONG_AS_THE_PROFILE
    # Everybody comes of age.
    if part == "age":
        of_age = plain_words(said).startswith("yes")
        return Holds.AS_LONG_AS_THE_PROFILE if of_age else Holds.UNTIL_IT_PASSES
    itself = _LASTS.sub(" ", said)
    if names_a_time(itself) or (part in _NAMES_STATES and _NAMES_A_STATE.search(itself)):
        return Holds.UNTIL_IT_PASSES
    return Holds.AS_LONG_AS_THE_PROFILE if _is_plain(itself, part) else Holds.FOR_AN_UNKNOWN_TIME


def names_a_time(said: str) -> bool:
    return _NAMES_A_TIME.search(said) is not None


def _is_plain(said: str, part: RestsOn) -> bool:
    if part == "home":
        return _MORE_THAN_A_PLACE.search(said) is None
    known = _plain_answers().get(part)
    return known is None or all(
        word.isdecimal() or word in known for word in plain_words(said).split()
    )


@cache
def _plain_answers() -> Mapping[RestsOn, frozenset[str]]:
    listed = files(__package__).joinpath("plain_answers.toml")
    return _LISTED.validate_python(tomllib.loads(listed.read_text(encoding="utf-8")))
