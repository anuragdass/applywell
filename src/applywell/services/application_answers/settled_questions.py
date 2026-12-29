"""The questions that the profile answers by itself, and what it answers.

As with work permission, a question counts only when every word of it is known: "remote" in "Have
you led remote teams?" asks nothing about the workplaces that a person accepts. Names are compared
as a whole, so that "Excel" is not "Microsoft Excel VBA". Whatever is not certain has no answer.
"""

import re
from dataclasses import dataclass
from typing import Final, Literal, Protocol

from applywell.schemas.jobs import Workplace
from applywell.services.application_answers.named_places import countries_of, usual_country_of
from applywell.services.application_answers.wording import plain_words
from applywell.services.comparable_text import fold
from applywell.services.places import with_larger_country

_NOW: Final = r"(?: currently| presently| now| already)?"
_WISHES: Final = (
    rf"(?:are|would) you{_NOW}(?: be)?"
    r" (?:able|open|willing|happy|comfortable|prepared|ready|ok|okay)"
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
    rf"{_YOUR}(?:(?:current|home) )?(?P<part>city|state|region|country|location)(?: of residence)?"
    rf"|(?:(?:what|which) (?P<asked_part>city|state|country)|where) do you{_NOW}"
    r" (?:live|reside)(?: in)?"
    rf"|where are you{_NOW} (?:located|based|living)"
)
_WORKPLACE: Final = re.compile(
    rf"(?:{_WISHES}(?: to| with)?(?: work| working)?|(?:can|could) you work)"
    r"(?: in)?(?: an?)?(?: fully)?"
    r" (?:(?P<remote>remote|remotely|from home)|(?P<hybrid>hybrid)"
    r"|on ?site|in person|in (?:an|the|our) office|in office)"
    rf"(?: work)?(?: (?:job|position|role|setting|environment|model|schedule))?{_THIS_JOB}"
)
_WHICH_WORKPLACE: Final = re.compile(
    rf"{_YOUR}(?:preferred|desired) work(?:ing|place)?"
    r"(?: (?:arrangement|mode|model|setting|style|type))?(?: preference)?"
)
_WORKPLACES: Final[tuple[tuple[Workplace, str, re.Pattern[str]], ...]] = (
    ("remote", "Remote", re.compile(r"(?:fully )?remote")),
    ("hybrid", "Hybrid", re.compile(r"hybrid")),
    ("onsite", "On-site", re.compile(r"(?:fully )?(?:on ?site|in person|in (?:the )?office)")),
)
_MOVING: Final = re.compile(
    rf"(?:{_WISHES} (?:to|with) (?:relocate|relocating|relocation|move|moving)"
    rf"|(?:would|can|could) you (?:consider )?(?:relocate|relocating|move|moving))"
    rf"(?: to (?:(?P<elsewhere>another (?:city|state|country))|{_PLACE}))?{_THIS_JOB}"
)
_OF_WORK: Final = r"(?: (?:total|overall|work|working))*"
_YEARS: Final = re.compile(
    r"do you have (?:at least |a minimum of |(?P<over>over |more than ))?"
    rf"(?P<years>\d+|{'|'.join(_NUMBERS)})"
    rf"(?: or more| plus)? years(?: or more)?(?: of)?{_OF_WORK} experience(?: in total)?"
)
_HOW_MANY_YEARS: Final = re.compile(
    rf"(?:how many )?(?:total )?years of{_OF_WORK} experience(?: do you have)?(?: in total)?"
)
_LENGTH: Final = re.compile(
    r"(?:(?P<more>more than|over|>)|(?P<least>at least|from))?\s*(?P<low>\d+)\s*"
    r"(?:(?P<up>\+|or more|plus|and above)|(?:-|to)\s*(?P<high>\d+))?\s*(?:years?)?"
    r"(?P<up_behind>\s*(?:\+|or more|and above))?(?: of experience)?"
)
_DEGREE: Final = re.compile(
    r"(?:do you (?:have|hold)|have you (?:completed|earned|obtained|received))"
    r" (?:an? )?(?P<degree>\w+(?: \w+){0,7}?)(?: or (?:higher|above|equivalent))?"
)
_HIGHEST: Final = re.compile(
    rf"{_YOUR}(?:the )?highest (?:level of )?(?:education|degree|qualification)"
    r"(?: (?:level|obtained|completed|earned|achieved|attained))?"
    r"|what is the highest (?:level of education|degree|qualification)"
    r" you have (?:obtained|completed|earned|achieved|attained)"
)
_FOUND: Final = re.compile(
    r"(?:how|where) did you (?:first )?(?:hear|learn|find out|find|see)(?: about| of)?"
    r" (?:us|(?:this|the|our) (?:job|position|role|opening|opportunity|vacancy|company))"
    r"(?: posted| advertised)?(?: (?:at|with) us)?"
)
_OWN_PAGE: Final = re.compile(
    r"(?:(?:the|your|our|company|companys|corporate|employer|employers|career|careers) )*"
    r"(?:web ?site|careers? (?:page|site|website))"
)
_PRESENT_TITLE: Final = re.compile(
    rf"{_YOUR}(?:current|present) (?:job title|title|job|position|role)"
)
_PRESENT_EMPLOYER: Final = re.compile(rf"{_YOUR}(?:current|present) (?:employer|company)")
_IS_EMPLOYED: Final = re.compile(r"are you (?:currently|presently|now) (?:employed|working)")
_SKILL: Final = (
    re.compile(r"(?:do you have|have you)(?: any)? experience (?:with|in|using|of) (?P<name>.+)"),
    re.compile(r"do you have(?: any)? (?P<name>.+) experience"),
    re.compile(r"have you(?: ever)? used (?P<name>.+)"),
    re.compile(r"do you know(?: how to use)? (?P<name>.+)"),
    re.compile(r"are you familiar with (?P<name>.+)"),
)
_LANGUAGE: Final = (re.compile(r"(?:do|can) you speak (?P<name>.+)"),)
_CERTIFICATE: Final = (
    re.compile(
        r"do you (?:have|hold) (?:an? |the )?(?P<name>.+?)(?: (?:certification|certificate))?"
    ),
    re.compile(r"are you (?P<name>.+) certified"),
)

type Verdict = Literal["yes", "no", "unknown"]
"""Unknown: the question is about this fact, but goes further than the fact does."""


class Settles(Protocol):
    def verdict(self, asked: str) -> Verdict | None:
        """None when it is no question for a yes or a no about this fact alone."""

    def says(self, asked: str) -> str | None:
        """The answer in words."""

    def is_named(self, asked: str, said: str) -> bool:
        """Whether a choice on offer is another name for the answer, such as "5+" for 7 years."""


@dataclass(frozen=True, slots=True)
class LivesIn:
    written: str
    parts: tuple[tuple[str, ...], ...]
    """Every name of the city, the region where it is known, and the country."""
    country: str

    def verdict(self, asked: str) -> Verdict | None:
        found = _HOME.fullmatch(asked)
        place = found and (found["place"] or found["resident_of"])
        countries = countries_of(place) if place else None
        if not place or countries is None:
            return None
        if self.may_be_called(place):
            # Many cities share their name with a better known one.
            return "yes" if usual_country_of(place) == self.country else "unknown"
        # Only another country is certain: a city can have two names, or lie in the area of another.
        home = with_larger_country(frozenset((self.country,)))
        return "unknown" if with_larger_country(countries) & home else "no"

    def says(self, asked: str) -> str | None:
        if _WHERE.fullmatch(asked) is None:
            return None
        names = self._names(asked)
        return self.written if len(names) == len(self.parts) else names[0][0] if names else None

    def is_named(self, asked: str, said: str) -> bool:
        if _WHERE.fullmatch(asked) is None:
            return False
        names = "|".join(re.escape(name) for part in self._names(asked) for name in _plain(part))
        words = plain_words(said)
        if not names or re.fullmatch(rf"(?:{names})(?: (?:{names}))*", words) is None:
            return False
        asks_for_one_part = len(self._names(asked)) < len(self.parts)
        if asks_for_one_part or words not in _plain(self.parts[0]):
            return True
        return countries_of(words) is None or usual_country_of(words) == self.country

    def may_be_called(self, place: str) -> bool:
        return any(place in _plain(part) for part in self.parts)

    def is_certainly_at(self, location: str) -> bool:
        city, *larger = (f"(?:{'|'.join(map(re.escape, _plain(part)))})" for part in self.parts)
        words = plain_words(location)
        # Without its region it can be another city of the same name.
        if not larger:
            return False
        nearest, *country = larger
        whole = rf"{city} {nearest}" + "".join(f"(?: {one})?" for one in country)
        return re.fullmatch(whole, words) is not None

    def _names(self, asked: str) -> tuple[tuple[str, ...], ...]:
        found = _WHERE.fullmatch(asked)
        match found and (found["part"] or found["asked_part"]):
            case "city":
                return self.parts[:1]
            case "country":
                return self.parts[-1:]
            case "state" | "region":
                return self.parts[1:-1]
            case _:
                return self.parts


@dataclass(frozen=True, slots=True)
class AcceptsWorkplaces:
    accepted: frozenset[Workplace]
    job_is_in_reach: bool

    def verdict(self, asked: str) -> Verdict | None:
        found = _WORKPLACE.fullmatch(asked)
        if found is None:
            return None
        wanted: Workplace = (
            "remote" if found["remote"] else "hybrid" if found["hybrid"] else "onsite"
        )
        if wanted in self.accepted:
            return "yes" if wanted == "remote" or self.job_is_in_reach else "unknown"
        # Partly in an office is some of both.
        return "no" if wanted == "remote" or self.accepted == {"remote"} else "unknown"

    def says(self, asked: str) -> str | None:
        """Who accepts several has not said which of them they like best."""
        if len(self.accepted) > 1 or _WHICH_WORKPLACE.fullmatch(asked) is None:
            return None
        return next(name for one, name, _ in _WORKPLACES if one in self.accepted)

    def is_named(self, asked: str, said: str) -> bool:
        named = (one for one, _, names in _WORKPLACES if names.fullmatch(plain_words(said)))
        return self.says(asked) is not None and any(one in self.accepted for one in named)


@dataclass(frozen=True, slots=True)
class WouldMove:
    """To another city, which says nothing of another country."""

    willing: bool
    home: LivesIn
    job_country: str | None
    """Which is meant where the question names no place. None when it is not certain."""

    def verdict(self, asked: str) -> Verdict | None:
        found = _MOVING.fullmatch(asked)
        if found is None:
            return None
        if found["elsewhere"] and not self.willing:
            return "no"
        place = found["place"]
        countries = countries_of(place) if place else _only(self.job_country)
        if place and countries is None:
            return None
        if countries is None or (place and self.home.may_be_called(place)):
            return "unknown"
        if not self.willing:
            home = with_larger_country(frozenset((self.home.country,)))
            return "unknown" if with_larger_country(countries) & home else "no"
        meant = usual_country_of(place) if place else self.job_country
        goes_further = found["elsewhere"] in ("another state", "another country")
        return "yes" if meant == self.home.country and not goes_further else "unknown"

    def says(self, asked: str) -> None:
        return None

    def is_named(self, asked: str, said: str) -> bool:
        return False


@dataclass(frozen=True, slots=True)
class HasWorked:
    full_years: int

    def verdict(self, asked: str) -> Verdict | None:
        found = _YEARS.fullmatch(asked)
        if found is None:
            return None
        years = found["years"]
        wanted = int(years) if years.isdigit() else _NUMBERS.index(years) + 1
        # Never a no, since a profile may leave out old jobs.
        is_enough = wanted < self.full_years if found["over"] else wanted <= self.full_years
        return "yes" if is_enough else "unknown"

    def says(self, asked: str) -> str | None:
        return str(self.full_years) if _HOW_MANY_YEARS.fullmatch(asked) else None

    def is_named(self, asked: str, said: str) -> bool:
        found = _LENGTH.fullmatch(fold(said).strip())
        if found is None or not _HOW_MANY_YEARS.fullmatch(asked):
            return False
        low = int(found["low"])
        if found["high"]:
            # Some months more than the highest number are more than it.
            return low <= self.full_years < int(found["high"])
        if found["more"]:
            return low < self.full_years
        is_open = found["least"] or found["up"] or found["up_behind"]
        return low <= self.full_years if is_open else low == self.full_years


@dataclass(frozen=True, slots=True)
class HoldsDegree:
    """A finished one."""

    names: tuple[str, ...]
    """What the degree and its level are called, the person's own words first."""
    subject: str | None
    is_only: bool

    def verdict(self, asked: str) -> Verdict | None:
        """Never a no, since the profile may not list every degree."""
        found = _DEGREE.fullmatch(asked)
        if found is None:
            return None
        names = _plain(self.names)
        held = names | {"degree"} if any("degree" in name for name in names) else names
        if self.subject:
            held |= {f"{name} in {plain_words(self.subject)}" for name in held}
        return "yes" if found["degree"] in held else None

    def says(self, asked: str) -> str | None:
        return self.names[0] if self.is_only and _HIGHEST.fullmatch(asked) else None

    def is_named(self, asked: str, said: str) -> bool:
        return self.says(asked) is not None and plain_words(said) in _plain(self.names)


@dataclass(frozen=True, slots=True)
class HasJob:
    """The one that the person has now."""

    title: str | None
    employer: str | None

    def verdict(self, asked: str) -> Verdict | None:
        return "yes" if _IS_EMPLOYED.fullmatch(asked) else None

    def says(self, asked: str) -> str | None:
        if _PRESENT_TITLE.fullmatch(asked):
            return self.title
        return self.employer if _PRESENT_EMPLOYER.fullmatch(asked) else None

    def is_named(self, asked: str, said: str) -> bool:
        return plain_words(said) == plain_words(self.says(asked) or "") != ""


@dataclass(frozen=True, slots=True)
class HasListed:
    """A skill, a language or a certificate, by its whole name."""

    name: str
    questions: tuple[re.Pattern[str], ...]

    def verdict(self, asked: str) -> Verdict | None:
        """Never a no, since the profile may not list everything."""
        found = (question.fullmatch(asked) for question in self.questions)
        name = plain_words(self.name)
        return "yes" if any(one and one["name"] == name for one in found) else None

    def says(self, asked: str) -> None:
        return None

    def is_named(self, asked: str, said: str) -> bool:
        return False


@dataclass(frozen=True, slots=True)
class FoundOnOwnPage:
    """The job, on the employer's own page."""

    company: str | None

    def verdict(self, asked: str) -> None:
        return None

    def says(self, asked: str) -> str | None:
        name = plain_words(self.company or "")
        about_us = re.sub(rf"\b{re.escape(name)}\b", "us", asked) if name else asked
        return "Your careers page" if _FOUND.fullmatch(about_us) else None

    def is_named(self, asked: str, said: str) -> bool:
        return self.says(asked) is not None and _OWN_PAGE.fullmatch(plain_words(said)) is not None


def has_skill(name: str) -> HasListed:
    return HasListed(name, _SKILL)


def speaks(name: str) -> HasListed:
    return HasListed(name, _LANGUAGE)


def is_certified(name: str) -> HasListed:
    return HasListed(re.sub(r"(?i)\s+(?:certification|certificate)$", "", name), _CERTIFICATE)


def _only(country: str | None) -> frozenset[str] | None:
    return frozenset((country,)) if country else None


def _plain(names: tuple[str, ...]) -> frozenset[str]:
    return frozenset(map(plain_words, names))
