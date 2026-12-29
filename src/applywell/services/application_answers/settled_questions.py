"""The questions that the profile answers by itself, and what it answers.

As with work permission, a question counts only when every word of it is known, and only where a
fact is the answer as it stands. What has to be concluded from a fact, such as whether the person
would move for this job, is for them to say. So nothing here is ever answered with a no.
"""

import re
from dataclasses import dataclass
from typing import Final, Protocol

from applywell.services.application_answers.wording import plain_words
from applywell.services.comparable_text import fold
from applywell.services.place_names import gazetteer, words_of

_NOW: Final = r"(?: currently| presently| now| already)?"
_YOUR: Final = r"(?:(?:what|which) (?:is|are) your |your )?"
_CITY_AND_COUNTRY: Final = 2
_NUMBERS: Final = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")

_COUNTRY: Final = re.compile(
    rf"(?:do you{_NOW} (?:live|reside)|are you{_NOW} (?:living|residing|located|based)) in"
    r" (?:the )?(?P<country>.+)"
    rf"|are you{_NOW} a resident of (?:the )?(?P<resident_of>.+)"
)
_PART_OF_HOME: Final = re.compile(
    rf"{_YOUR}(?:(?:current|home) )?(?P<part>city|state|country)(?: of residence)?"
    rf"|(?:what|which) (?P<asked_part>city|state|country) do you{_NOW} (?:live|reside)(?: in)?"
)
_WHERE: Final = re.compile(
    rf"{_YOUR}(?:current|home) location"
    rf"|where do you{_NOW} (?:live|reside)|where are you{_NOW} (?:located|based|living)"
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


class Settles(Protocol):
    def is_true(self, asked: str) -> bool:
        """Whether it is a question for a yes or a no that this fact alone answers with yes."""

    def says(self, asked: str) -> str | None:
        """The answer in words."""

    def is_named(self, asked: str, said: str) -> bool:
        """Whether a choice on offer is another name for the answer, such as "5+" for 7 years."""


@dataclass(frozen=True, slots=True)
class LivesIn:
    written: str
    parts: tuple[tuple[str, ...], ...]
    """Every name of the city, the region where it is known, and the country."""

    def is_true(self, asked: str) -> bool:
        """Of the country alone. Cities and regions share their names with others."""
        found = _COUNTRY.fullmatch(asked)
        place = found and (found["country"] or found["resident_of"])
        return bool(place) and place in {
            plain_words(name) for name in self.parts[-1] if _is_one_country(name)
        }

    def says(self, asked: str) -> str | None:
        if _WHERE.fullmatch(asked):
            return self.written
        names = self._part(asked)
        return names[0] if names else None

    def is_named(self, asked: str, said: str) -> bool:
        """A city on a list can be another one of the same name."""
        names = self._part(asked)
        return names != self.parts[0] and plain_words(said) in map(plain_words, names)

    def _part(self, asked: str) -> tuple[str, ...]:
        found = _PART_OF_HOME.fullmatch(asked)
        match found and (found["part"] or found["asked_part"]):
            case "city":
                return self.parts[0]
            case "state" if len(self.parts) > _CITY_AND_COUNTRY:
                return self.parts[1]
            case "country":
                return self.parts[-1]
            case _:
                return ()


@dataclass(frozen=True, slots=True)
class HasWorked:
    full_years: int

    def is_true(self, asked: str) -> bool:
        found = _YEARS.fullmatch(asked)
        if found is None:
            return False
        years = found["years"]
        wanted = int(years) if years.isdigit() else _NUMBERS.index(years) + 1
        return wanted < self.full_years if found["over"] else wanted <= self.full_years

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
        # Some months more can also be meant by another choice, such as "More than 10".
        return is_open is not None and low <= self.full_years


@dataclass(frozen=True, slots=True)
class HasJob:
    """The one that the person has now."""

    title: str | None
    employer: str | None

    def is_true(self, asked: str) -> bool:
        return _IS_EMPLOYED.fullmatch(asked) is not None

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

    def is_true(self, asked: str) -> bool:
        found = (question.fullmatch(asked) for question in self.questions)
        name = plain_words(self.name)
        return any(one and one["name"] == name for one in found)

    def says(self, asked: str) -> None:
        return None

    def is_named(self, asked: str, said: str) -> bool:
        return False


@dataclass(frozen=True, slots=True)
class FoundOnOwnPage:
    """The job, on the employer's own page."""

    company: str | None

    def is_true(self, asked: str) -> bool:
        return False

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


def _is_one_country(name: str) -> bool:
    """Georgia is also a state."""
    known = gazetteer().names.get(words_of(name))
    return known is None or len(known.countries) == 1
