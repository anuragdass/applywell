"""The questions that code answers from the profile by itself, and what it answers.

As with work permission, a question counts only when every word of it is known, and only where a
fact is the answer as it stands: where the person lives, and where Applywell found the job.
Everything else a profile tells less of than an answer claims, such as how well somebody speaks a
language, so it is suggested to the person instead. Nothing here is ever answered with a no.
"""

import re
from dataclasses import dataclass
from typing import Final, Protocol

from applywell.services.application_answers.wording import plain_words
from applywell.services.place_names import gazetteer, words_of
from applywell.services.places import SpelledHome

_NOW: Final = r"(?: currently| presently| now| already)?"
_YOUR: Final = r"(?:(?:what|which) (?:is|are) your |your )?"

_COUNTRY: Final = re.compile(
    rf"(?:do you{_NOW} (?:live|reside)|are you{_NOW} (?:living|residing|located|based)) in"
    r" (?:the )?(?P<country>.+)"
)
_PART_OF_HOME: Final = re.compile(
    rf"{_YOUR}(?:current )?(?P<part>city|state|country)(?: of residence)?"
    rf"|(?:what|which) (?P<asked_part>city|state|country) do you{_NOW} (?:live|reside)(?: in)?"
)
_WHERE: Final = re.compile(
    rf"{_YOUR}current location"
    rf"|where do you{_NOW} (?:live|reside)|where are you{_NOW} (?:located|based|living)"
)
# How somebody knows the employer is another question, which only they can answer.
_FOUND: Final = re.compile(
    r"(?:how|where) did you (?:first )?(?:hear|learn|find out|find|see)(?: about| of)?"
    r" (?:this|the|our) (?:job|position|role|opening|opportunity|vacancy)"
    r"(?: posted| advertised)?(?: (?:at|with) us)?"
)
_OWN_PAGE: Final = re.compile(
    r"(?:(?:the|your|our|company|companys|corporate|employer|employers|career|careers) )*"
    r"(?:web ?site|careers? (?:page|site|website))"
)


class Settles(Protocol):
    def is_true(self, asked: str) -> bool:
        """Whether it is a question for a yes or a no that this fact alone answers with yes."""

    def says(self, asked: str) -> str | None:
        """The answer in words."""

    def is_named(self, asked: str, said: str) -> bool:
        """Whether a choice on offer is another name for the answer, such as "USA"."""


@dataclass(frozen=True, slots=True)
class LivesIn:
    written: str
    home: SpelledHome

    def is_true(self, asked: str) -> bool:
        """Of the country alone. Cities and regions share their names with others."""
        found = _COUNTRY.fullmatch(asked)
        return found is not None and found["country"] in {
            plain_words(name) for name in self.home.country if _is_one_country(name)
        }

    def says(self, asked: str) -> str | None:
        if _WHERE.fullmatch(asked):
            return self.written
        names = self._part(asked)
        return names[0] if names else None

    def is_named(self, asked: str, said: str) -> bool:
        """A city on a list can be another one of the same name."""
        names = self._part(asked)
        return names != (self.home.city,) and plain_words(said) in map(plain_words, names)

    def _part(self, asked: str) -> tuple[str, ...]:
        found = _PART_OF_HOME.fullmatch(asked)
        match found and (found["part"] or found["asked_part"]):
            case "city":
                return (self.home.city,)
            case "state":
                return self.home.region
            case "country":
                return self.home.country
            case _:
                return ()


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


def _is_one_country(name: str) -> bool:
    """Georgia is also a state."""
    known = gazetteer().names.get(words_of(name))
    return known is None or len(known.countries) == 1
