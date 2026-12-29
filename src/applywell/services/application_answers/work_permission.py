"""Answers a question about work permission from what the person stated for that country.

A question counts only when every word of it is known. Any other wording may ask for something
else ("a work permit", "in Canada", "i.e. without sponsorship"), so it goes to the person.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Final, Self
from uuid import UUID

from applywell.schemas.application_forms import Question
from applywell.schemas.profile import (
    ConfirmedFact,
    Market,
    WorkEligibility,
    work_eligibility_kind,
)
from applywell.services.application_answers.wording import plain_words
from applywell.services.job_places import read_only_market

_NAMED_COUNTRIES: Final[Mapping[Market, str]] = {
    "us": r"(?:the )?(?:united states(?: of america)?|usa?|u s(?: a)?)",
    "india": "india",
}
_JOB = r"(?:th(?:e|is) )?(?:job|position|role)"
_OF_THE_JOB = (
    r"(?:this (?:country|location)"
    r"|the (?:country|location) (?:in|for) which (?:you are applying|youre applying|you applied)"
    r"(?: for a (?:job|position|role)| to work)?"
    rf"|the (?:country|location) (?:where|in which) {_JOB}(?: youre applying for)? is"
    r" (?:located|based)"
    r"|the country where you are applying(?: to work)?"
    rf"|the (?:stated )?location of {_JOB})"
)
_AUTHORIZED = (
    r"(?:are you(?: currently| legally| lawfully)*"
    r" (?:authori[sz]ed|eligible|entitled|permitted|allowed) to(?: legally| lawfully)? work"
    r"(?: legally| lawfully)?(?: full time)?"
    r"|do you(?: currently)? have the legal right to work)"
)
_SPONSORED = (
    r"(?:do|will) you(?P<now> now)?(?: or(?: will you)?)?(?P<future> in the future)?"
    r" (?:require|need)"
    r"(?: (?:immigration|visa|employment|employer|company|work|h ?1b))* sponsorship"
    r"(?: for (?:an )?(?:employment|work)(?: visa| authori[sz]ation)?(?: status)?)?"
    r"(?: (?:in order )?to(?: legally| lawfully)? work(?: legally| lawfully)?)?"
)


@dataclass(frozen=True, slots=True)
class JobAsked:
    company: str | None
    market: Market | None
    """Only when the job is certain to be in that one country."""
    locations: tuple[str, ...] = ()

    @classmethod
    def at(cls, company: str | None, locations: tuple[str, ...]) -> Self:
        return cls(company, read_only_market(locations), locations)


@dataclass(frozen=True, slots=True)
class Permission:
    answer: bool
    fact_id: UUID


@dataclass(frozen=True, slots=True)
class _Stated:
    permission: WorkEligibility
    fact_id: UUID


def find_permission(
    question: Question, job: JobAsked, facts: Mapping[str, ConfirmedFact]
) -> Permission | None:
    # A description can turn the question into a narrower one.
    if plain_words(question.description):
        return None
    asked = plain_words(question.label)
    company = plain_words(job.company or "")
    if found := _questions(_AUTHORIZED, company).fullmatch(asked):
        return _may_work(found, _stated(found, job, facts))
    if found := _questions(_SPONSORED, company).fullmatch(asked):
        return _needs_sponsor(found, _stated(found, job, facts))
    return None


def asks_about_permission(asked: str) -> bool:
    """And about nothing else. Of a question in plain words, which names no employer."""
    return any(
        _questions(start, "").fullmatch(asked) is not None for start in (_AUTHORIZED, _SPONSORED)
    )


def _may_work(found: re.Match[str], stated: _Stated | None) -> Permission | None:
    if stated is None:
        return None
    # A visa sponsored by one employer does not let the person work for another.
    if (
        (found["company"] or found["company_last"])
        and stated.permission.authorized
        and stated.permission.needs_sponsorship
    ):
        return None
    return Permission(stated.permission.authorized, stated.fact_id)


def _needs_sponsor(found: re.Match[str], stated: _Stated | None) -> Permission | None:
    if stated is None:
        return None
    # The profile says "now or later", which settles one of the two only when it is a no.
    about_both = found["after"] or (found["now"] and found["future"])
    if stated.permission.needs_sponsorship and not about_both:
        return None
    return Permission(stated.permission.needs_sponsorship, stated.fact_id)


def _stated(
    found: re.Match[str], job: JobAsked, facts: Mapping[str, ConfirmedFact]
) -> _Stated | None:
    market: Market | None = "us" if found["us"] else "india" if found["india"] else job.market
    if market is None:
        return None
    fact = facts.get(work_eligibility_kind(market))
    if fact is None or not isinstance(fact.value, WorkEligibility):
        return None
    return _Stated(fact.value, fact.id)


@lru_cache(maxsize=256)
def _questions(start: str, company: str) -> re.Pattern[str]:
    employers = "|".join(filter(None, (re.escape(company), "our company", "us")))
    employer = rf" (?:for|at) (?:{employers})"
    place = (
        rf" in (?:(?P<us>{_NAMED_COUNTRIES['us']})|(?P<india>{_NAMED_COUNTRIES['india']})"
        rf"|{_OF_THE_JOB})"
    )
    return re.compile(
        rf"{start}(?P<company>{employer})?(?:{place})?(?P<company_last>{employer})?"
        r"(?P<after> now or in the future)?"
    )
