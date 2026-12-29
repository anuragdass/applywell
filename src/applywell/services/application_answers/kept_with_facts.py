"""Whether the profile still says what it said when the person gave an answer for all jobs."""

import hashlib
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Final

from applywell.schemas.application_answers import GivenAnswer, RestsOn
from applywell.schemas.profile import WORK_ELIGIBILITY_KINDS, ConfirmedFact
from applywell.services.time_worked import MONTHS_IN_YEAR, time_worked

_KINDS: Final[Mapping[RestsOn, tuple[str, ...]]] = {
    "home": ("residence",),
    "name": ("full_name",),
    "job": ("job",),
    "experience": ("job", "skill"),
    "study": ("education",),
    "language": ("language",),
    "certificate": ("certification",),
    "link": ("link",),
    "permission": WORK_ELIGIBILITY_KINDS,
    "nothing": (),
}


def still_counts(given: GivenAnswer, facts: Sequence[ConfirmedFact], *, today: date) -> bool:
    return (
        given.rests_on is not None
        and facts_key(given.rests_on, facts, today=today) == given.facts_key
    )


def facts_key(part: RestsOn, facts: Sequence[ConfirmedFact], *, today: date) -> str:
    kinds = _KINDS[part]
    said = sorted(fact.value.model_dump_json() for fact in facts if fact.value.kind in kinds)
    if part == "experience":
        said.append(_years_so_far(facts, today))
    return hashlib.sha256("\n".join(said).encode()).hexdigest()


def _years_so_far(facts: Sequence[ConfirmedFact], today: date) -> str:
    """Experience grows by itself, so an answer about it is asked again as the years go by."""
    worked = time_worked(facts, today)
    years = (worked.fewest_months // MONTHS_IN_YEAR, worked.most_months // MONTHS_IN_YEAR)
    return f"{today.year} {years}"
