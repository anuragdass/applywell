"""Which jobs fit a person, and how much newer a better fit counts as being."""

from collections.abc import Collection, Sequence
from datetime import timedelta
from typing import Final
from uuid import UUID

from applywell.schemas.open_jobs import FitRule, RoleTerms
from applywell.schemas.skills import CountedSkill
from applywell.schemas.time_worked import TimeWorked
from applywell.services.time_worked import MONTHS_IN_YEAR

# A skill that more open postings name than this says little about any one of them.
RARE_SKILL_SHARE: Final = 0.1
RARE_SKILLS_ENOUGH: Final = 2
YEARS_SHORT_AT_MOST: Final = 1
TITLE_COUNTS_AS_NEWER_BY: Final = timedelta(days=60)
SKILL_COUNTS_AS_NEWER_BY: Final = timedelta(days=10)
SKILLS_COUNTED_IN_THE_ORDER: Final = 10


def fit_rule(
    roles: tuple[RoleTerms, ...],
    skills: Sequence[CountedSkill],
    confirmed: Collection[UUID],
    *,
    open_postings: int,
    worked: TimeWorked,
) -> FitRule:
    own_years = _most_years_if_certain(worked)
    return FitRule(
        roles=roles,
        written_skill_of_position=_written_skill_of_position(skills, confirmed, open_postings),
        enough=RARE_SKILLS_ENOUGH,
        title_newer_by=TITLE_COUNTS_AS_NEWER_BY,
        skill_newer_by=SKILL_COUNTS_AS_NEWER_BY,
        skills_counted=SKILLS_COUNTED_IN_THE_ORDER,
        own_years=own_years,
        asked_years_at_most=None if own_years is None else own_years + YEARS_SHORT_AT_MOST,
    )


def _written_skill_of_position(
    skills: Sequence[CountedSkill], confirmed: Collection[UUID], open_postings: int
) -> dict[int, int]:
    held = {
        position: tuple(fact_id for fact_id in skill.fact_ids if fact_id in confirmed)
        for position, skill in enumerate(skills)
    }
    written_as: dict[UUID, int] = {}
    for fact_ids in held.values():
        for fact_id in fact_ids:
            written_as[fact_id] = written_as.get(fact_id, 0) + 1
    # The most plainly written fact owns a shared position: brackets never make two skills of one.
    owners = {
        position: min(fact_ids, key=lambda fact_id: (written_as[fact_id], fact_id))
        for position, fact_ids in held.items()
        if fact_ids and _is_rare(skills[position], open_postings)
    }
    numbers = {owner: number for number, owner in enumerate(dict.fromkeys(owners.values()))}
    return {position: numbers[owner] for position, owner in owners.items()}


def _is_rare(skill: CountedSkill, open_postings: int) -> bool:
    return skill.open_count is not None and skill.open_count < open_postings * RARE_SKILL_SHARE


def _most_years_if_certain(worked: TimeWorked) -> float | None:
    """None where the person may have worked any time: no job to count, or one without dates."""
    if worked.uncounted or not worked.counted:
        return None
    return worked.most_months / MONTHS_IN_YEAR
