"""What a line of the profile settles, so that a yes or a no can rest on it.

As with work permission, a question counts only when every word of it is known: "remote" in "Have
you led remote teams?" asks nothing about the workplaces that a person accepts.
"""

import re
from dataclasses import dataclass
from typing import Final, Literal

from applywell.schemas.application_forms import Question
from applywell.schemas.jobs import Workplace
from applywell.services.application_answers.wording import plain_words
from applywell.services.comparable_text import fold
from applywell.services.place_names import gazetteer
from applywell.services.places import with_larger_country

_NOW: Final = r"(?: currently| presently| now| already)?"
_WISHES: Final = (
    rf"(?:are|would) you{_NOW}(?: be)? (?:open|willing|happy|comfortable|prepared|ready|ok|okay)"
)
_THIS_JOB: Final = r"(?: for (?:this|the) (?:job|position|role))?"
_YOUR: Final = r"(?:(?:what|which) (?:is|are) your |your )?"
_NUMBERS: Final = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_PLACE: Final = r"(?:the )?(?P<place>\w+(?: \w+){0,5})"

_HOME: Final = re.compile(
    rf"(?:do you{_NOW} (?:live|reside)|are you{_NOW} (?:living|residing|located|based)) in {_PLACE}"
    rf"|are you{_NOW} a resident of (?:the )?(?P<resident_of>\w+(?: \w+){{0,5}})"
)
_WHERE: Final = re.compile(
    rf"{_YOUR}(?:(?:current|home) )?(?:city|state|region|country|location)(?: of residence)?"
    rf"|(?:where|(?:what|which) (?:city|state|country)) do you{_NOW} (?:live|reside)(?: in)?"
    rf"|where are you{_NOW} (?:located|based|living)"
)
_WORKPLACE: Final = re.compile(
    rf"{_WISHES}(?: to| with)?(?: work| working)?(?: in)?(?: an?)?(?: fully)?"
    r" (?:(?P<remote>remote|remotely|from home)|(?P<hybrid>hybrid)"
    r"|on ?site|in person|in (?:an|the|our) office|in office)"
    rf"(?: work)?(?: (?:job|position|role|setting|environment|model|schedule))?{_THIS_JOB}"
)
_WHICH_WORKPLACE: Final = re.compile(
    rf"{_YOUR}(?:preferred|desired) work(?:ing|place)?"
    r"(?: (?:arrangement|location|mode|model|setting|style|type))?(?: preference)?"
)
_WORKPLACES: Final[tuple[tuple[Workplace, re.Pattern[str]], ...]] = (
    ("remote", re.compile(r"(?:fully )?remote")),
    ("hybrid", re.compile(r"hybrid")),
    ("onsite", re.compile(r"(?:fully )?(?:on ?site|in person|in (?:the )?office)")),
)
_MOVING: Final = re.compile(
    rf"(?:{_WISHES} (?:to|with) (?:relocate|relocating|relocation|move|moving)"
    rf"|(?:would|can|could) you (?:consider )?(?:relocate|relocating|move|moving))"
    rf"(?: to (?:(?P<elsewhere>another (?:city|state|country))|{_PLACE}))?{_THIS_JOB}"
)
_YEARS: Final = re.compile(
    r"do you have (?:at least |a minimum of |(?P<over>over |more than ))?"
    rf"(?P<years>\d+|{'|'.join(_NUMBERS)})"
    r"(?: or more| plus)? years(?: or more)?(?: of)?"
    r" (?:(?:total|overall|full time|professional|work|working) )*experience(?: in total)?"
)
_HOW_MANY_YEARS: Final = re.compile(
    r"(?:how many )?(?:total )?years of(?: (?:total|overall|full time|professional|work|working))*"
    r" experience(?: do you have)?(?: in total)?"
)
_LENGTH: Final = re.compile(
    r"(?:(?P<more>more than|over|>)|(?P<least>at least|from))?\s*(?P<low>\d+)\s*"
    r"(?:(?P<up>\+|or more|plus|and above)|(?:-|to)\s*(?P<high>\d+))?\s*(?:years?)?"
    r"(?P<up_behind>\s*(?:\+|or more|and above))?(?: of experience)?"
)
_DEGREE: Final = re.compile(
    r"do you (?:have|hold) (?:an? )?(?P<degree>\w+(?: \w+){0,4}?)"
    r"(?: or (?:higher|above|equivalent))?"
)
_HIGHEST: Final = re.compile(
    rf"{_YOUR}highest (?:level of )?(?:education|degree|qualification)"
    r"(?: (?:level|obtained|completed|earned|achieved|attained))?"
)
_FOUND: Final = re.compile(
    r"(?:how|where) did you (?:first )?(?:hear|learn|find out|find)(?: about| of)?"
    r" (?:us|(?:this|the|our) (?:job|position|role|opening|opportunity|vacancy|company))"
)
_OWN_PAGE: Final = re.compile(
    r"(?:(?:the|your|our|company|companys|corporate|employer|employers|career|careers) )*"
    r"(?:web ?site|careers? (?:page|site|website))"
)

type Verdict = Literal["yes", "no", "unknown"]
"""Unknown: the question is about this fact, but goes further than the fact does."""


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
        # Only another country is certain: a city can have two names, or lie in the area of another.
        home = with_larger_country(frozenset((self.country,)))
        return "unknown" if with_larger_country(countries) & home else "no"

    def is_named(self, asked: str, said: str) -> bool:
        names = "|".join(map(re.escape, self.names))
        place = re.compile(rf"(?:{names})(?: (?:{names}))*")
        return bool(_WHERE.fullmatch(asked) and place.fullmatch(plain_words(said)))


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
        return "no" if wanted == "remote" or self.accepted == {"remote"} else "unknown"

    def is_named(self, asked: str, said: str) -> bool:
        named = {one for one, names in _WORKPLACES if names.fullmatch(plain_words(said))}
        return _WHICH_WORKPLACE.fullmatch(asked) is not None and bool(named & self.accepted)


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

    def is_named(self, asked: str, said: str) -> bool:
        found = _LENGTH.fullmatch(fold(said).strip())
        if found is None or not _HOW_MANY_YEARS.fullmatch(asked):
            return False
        low = int(found["low"])
        if found["high"]:
            return low <= self.full_years <= int(found["high"])
        if found["more"]:
            return low < self.full_years
        is_open = found["least"] or found["up"] or found["up_behind"]
        return low <= self.full_years if is_open else low == self.full_years


@dataclass(frozen=True, slots=True)
class HoldsDegree:
    names: frozenset[str]
    """What the degree and its level are called, in plain words."""
    is_only: bool

    def verdict(self, asked: str) -> Verdict | None:
        """Never a no, since the profile may not list every degree."""
        found = _DEGREE.fullmatch(asked)
        return "yes" if found and found["degree"] in self.names else None

    def is_named(self, asked: str, said: str) -> bool:
        is_asked = self.is_only and _HIGHEST.fullmatch(asked) is not None
        return is_asked and plain_words(said) in self.names


@dataclass(frozen=True, slots=True)
class FoundOnOwnPage:
    """The job, on the employer's own page."""

    def is_named(self, asked: str, said: str) -> bool:
        is_asked = _FOUND.fullmatch(asked) is not None
        return is_asked and _OWN_PAGE.fullmatch(plain_words(said)) is not None


type Settles = LivesIn | AcceptsWorkplaces | WouldMove | HasWorked | HoldsDegree | FoundOnOwnPage


def verdict_on(question: Question, settles: Settles) -> Verdict | None:
    """None when the question asks for anything else as well."""
    # A description can turn the question into a narrower one.
    if plain_words(question.description) or isinstance(settles, FoundOnOwnPage):
        return None
    return settles.verdict(plain_words(question.label))


def names_the_fact(question: Question, settles: Settles, said: str) -> bool:
    """Whether the answer is another name for what the fact says, such as "5+ years" for ten."""
    if plain_words(question.description) or isinstance(settles, WouldMove):
        return False
    return settles.is_named(plain_words(question.label), said)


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
