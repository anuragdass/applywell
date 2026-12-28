"""What a line of the profile settles, so that a no can rest on it.

As with work permission, a question counts only when every word of it is known: "remote" in "Have
you led remote teams?" asks nothing about the workplaces that a person accepts.
"""

import re
from dataclasses import dataclass
from typing import Final, Literal

from applywell.schemas.application_forms import Question
from applywell.schemas.jobs import Workplace
from applywell.services.application_answers.wording import plain_words
from applywell.services.place_names import gazetteer

_NOW: Final = r"(?: currently| presently| now| already)?"
_WISHES: Final = (
    rf"(?:are|would) you{_NOW}(?: be)? (?:open|willing|happy|comfortable|prepared|ready|ok|okay)"
)
_THIS_JOB: Final = r"(?: for (?:this|the) (?:job|position|role))?"
_NUMBERS: Final = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_PLACE: Final = r"(?:the )?(?P<place>\w+(?: \w+){0,5})"

_HOME: Final = re.compile(
    rf"(?:do you{_NOW} (?:live|reside)|are you{_NOW} (?:living|residing|located|based)) in {_PLACE}"
    rf"|are you{_NOW} a resident of (?:the )?(?P<resident_of>\w+(?: \w+){{0,5}})"
)
_WORKPLACE: Final = re.compile(
    rf"{_WISHES}(?: to| with)?(?: work| working)?(?: in)?(?: an?)?(?: fully)?"
    r" (?:(?P<remote>remote|remotely|from home)|(?P<hybrid>hybrid)"
    r"|on ?site|in person|in (?:an|the|our) office|in office)"
    rf"(?: work)?(?: (?:job|position|role|setting|environment|model|schedule))?{_THIS_JOB}"
)
_MOVING: Final = re.compile(
    rf"(?:{_WISHES} (?:to|with) (?:relocate|relocating|relocation|move|moving)"
    rf"|would you (?:consider )?(?:relocate|relocating|move|moving))"
    rf"(?: to (?:(?P<elsewhere>another (?:city|state|country))|{_PLACE}))?{_THIS_JOB}"
)
_YEARS: Final = re.compile(
    r"do you have (?:at least |a minimum of |(?P<over>over |more than ))?"
    rf"(?P<years>\d+|{'|'.join(_NUMBERS)})"
    r"(?: or more| plus)? years(?: or more)?(?: of)?"
    r" (?:(?:total|overall|full time|professional|work|working) )*experience(?: in total)?"
)

type Verdict = Literal["yes", "no", "open", "unknown"]
"""Open: the fact settles it, but how takes more than words. Unknown: the fact stops short of it."""


@dataclass(frozen=True, slots=True)
class LivesIn:
    names: frozenset[str]
    """Every name of the city, the region and the country, in plain words."""
    country: str

    def verdict(self, asked: str) -> Verdict | None:
        found = _HOME.fullmatch(asked)
        place = found and (found["place"] or found["resident_of"])
        countries = _countries_of(place) if place else None
        if countries is None:
            return None
        if place in self.names:
            return "yes"
        return "open" if self.country in countries else "no"


@dataclass(frozen=True, slots=True)
class AcceptsWorkplaces:
    accepted: frozenset[Workplace]

    def verdict(self, asked: str) -> Verdict | None:
        found = _WORKPLACE.fullmatch(asked)
        if found is None:
            return None
        wanted: Workplace = (
            "remote" if found["remote"] else "hybrid" if found["hybrid"] else "onsite"
        )
        if wanted in self.accepted:
            return "yes"
        # Partly in an office is some of both.
        return "no" if wanted == "remote" or self.accepted == {"remote"} else "open"


@dataclass(frozen=True, slots=True)
class WouldMove:
    willing: bool
    country: str | None
    """Where the person lives, since moving to another city says nothing of another country."""

    def verdict(self, asked: str) -> Verdict | None:
        found = _MOVING.fullmatch(asked)
        if found is None:
            return None
        place = found["place"]
        if place and _countries_of(place) is None:
            return None
        if not self.willing:
            return "no"
        is_abroad = bool(place) and _usual_country_of(place) != self.country
        goes_further = found["elsewhere"] in ("another state", "another country")
        return "unknown" if is_abroad or goes_further else "yes"


@dataclass(frozen=True, slots=True)
class HasWorked:
    full_years: int

    def verdict(self, asked: str) -> Verdict | None:
        found = _YEARS.fullmatch(asked)
        if found is None:
            return None
        years = found["years"]
        wanted = int(years) if years.isdigit() else _NUMBERS.index(years) + 1
        if found["over"] and wanted == self.full_years:
            return "unknown"
        return "yes" if wanted <= self.full_years else "no"


type Settles = LivesIn | AcceptsWorkplaces | WouldMove | HasWorked


def verdict_on(question: Question, settles: Settles) -> Verdict | None:
    """None when the question asks for anything else as well."""
    # A description can turn the question into a narrower one.
    if plain_words(question.description):
        return None
    return settles.verdict(plain_words(question.label))


def _usual_country_of(words: str) -> str | None:
    """The one that is meant, as by "London". None when that is not clear."""
    countries = _countries_of(words) or frozenset()
    if len(countries) == 1:
        return next(iter(countries))
    named = gazetteer().names.get(tuple(words.split()))
    return named.usual if named else None


def _countries_of(words: str) -> frozenset[str] | None:
    """Where the place may be. None unless the words are names of places alone."""
    names, codes, left = gazetteer().names, gazetteer().codes, tuple(words.split())
    if left not in names and left[-1] == "area":
        left = left[:-1]
    countries: frozenset[str] | None = None
    while left:
        longest = next((end for end in range(len(left), 0, -1) if left[:end] in names), 0)
        if longest:
            found = names[left[:longest]].countries
        elif countries is not None and left[0] in codes:
            longest, found = 1, codes[left[0]].countries
        else:
            return None
        countries = found if countries is None else countries & found
        left = left[longest:]
    return countries
