"""Which jobs fit a person, how much newer a better fit counts as being, and why."""

from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from datetime import timedelta
from itertools import chain
from typing import Final
from uuid import UUID

from applywell.schemas.job_fit import JobFit, PostingSignals, YearsAsked, YearsComparison
from applywell.schemas.job_traits import (
    AcceptedTraits,
    LevelMismatch,
    PreferenceMismatch,
    WorkplaceMismatch,
)
from applywell.schemas.open_jobs import FitRule, WantedRole
from applywell.schemas.skills import CountedSkill
from applywell.schemas.time_worked import TimeWorked
from applywell.services.time_worked import MONTHS_IN_YEAR, most_years_if_certain

# A skill that more open postings name than this says little about any one of them.
RARE_SKILL_SHARE: Final = 0.1
RARE_SKILLS_ENOUGH: Final = 2
YEARS_SHORT_AT_MOST: Final = 1
TITLE_COUNTS_AS_NEWER_BY: Final = timedelta(days=60)
SKILL_COUNTS_AS_NEWER_BY: Final = timedelta(days=10)
SKILLS_COUNTED_IN_THE_ORDER: Final = 10


def fit_rule(
    roles: tuple[WantedRole, ...],
    skills: Sequence[CountedSkill],
    confirmed: Collection[UUID],
    *,
    open_postings: int,
    worked: TimeWorked,
) -> FitRule:
    own_years = most_years_if_certain(worked)
    return FitRule(
        roles=roles,
        written_skill_of_position=_written_skill_of_position(skills, confirmed, open_postings),
        enough=RARE_SKILLS_ENOUGH,
        title_newer_by=TITLE_COUNTS_AS_NEWER_BY,
        skill_newer_by=SKILL_COUNTS_AS_NEWER_BY,
        skills_counted=SKILLS_COUNTED_IN_THE_ORDER,
        asked_years_at_most=None if own_years is None else own_years + YEARS_SHORT_AT_MOST,
    )


def fit_of(
    signals: PostingSignals,
    roles: Sequence[WantedRole],
    skills: Sequence[CountedSkill],
    names: Mapping[UUID, str],
    worked: TimeWorked,
) -> JobFit:
    """`names` holds the confirmed skills; one removed since the last matching is still matched."""
    role = signals.role_position
    return JobFit(
        role=None if role is None else roles[role].name,
        skills=_skills_named(signals.skill_positions, skills, names),
        years=_years_asked(signals, worked),
        years_unclear=signals.experience_state == "unclear",
    )


def mismatch_of(signals: PostingSignals, accepted: AcceptedTraits) -> PreferenceMismatch:
    return PreferenceMismatch(
        level=None
        if signals.level_accepted
        else LevelMismatch(stated=signals.stated_levels, accepted=accepted.levels),
        workplace=None
        if signals.workplace_accepted
        else WorkplaceMismatch(stated=signals.stated_workplaces, accepted=accepted.workplaces),
        in_another_city=not signals.city_accepted,
    )


def _skills_named(
    positions: Sequence[int], skills: Sequence[CountedSkill], names: Mapping[UUID, str]
) -> tuple[str, ...]:
    owners = _owner_of_position(skills, names)
    rarest_first = sorted(
        (position for position in positions if position in owners),
        key=lambda position: (skills[position].open_count or 0, position),
    )
    return tuple(dict.fromkeys(names[owners[position]] for position in rarest_first))


def _years_asked(signals: PostingSignals, worked: TimeWorked) -> YearsAsked | None:
    if signals.minimum_years is None or signals.evidence is None:
        return None
    comparison = _compared(signals.minimum_years, worked)
    return YearsAsked(
        minimum_years=signals.minimum_years,
        evidence=signals.evidence,
        comparison=comparison,
        months_worked=worked.fewest_months if comparison == "met" else worked.most_months,
        worked_exactly=worked.fewest_months == worked.most_months and not worked.uncounted,
    )


def _compared(minimum_years: float, worked: TimeWorked) -> YearsComparison:
    if worked.fewest_months >= minimum_years * MONTHS_IN_YEAR:
        return "met"
    own_years = most_years_if_certain(worked)
    return "short" if own_years is not None and own_years < minimum_years else "unknown"


def _written_skill_of_position(
    skills: Sequence[CountedSkill], confirmed: Collection[UUID], open_postings: int
) -> dict[int, int]:
    owners = {
        position: owner
        for position, owner in _owner_of_position(skills, confirmed).items()
        if _is_rare(skills[position], open_postings)
    }
    numbers = {owner: number for number, owner in enumerate(dict.fromkeys(owners.values()))}
    return {position: numbers[owner] for position, owner in owners.items()}


def _owner_of_position(
    skills: Sequence[CountedSkill], confirmed: Collection[UUID]
) -> dict[int, UUID]:
    held = {
        position: tuple(fact_id for fact_id in skill.fact_ids if fact_id in confirmed)
        for position, skill in enumerate(skills)
    }
    written_as = Counter(chain.from_iterable(held.values()))
    # The most plainly written fact owns a shared position: brackets never make two skills of one.
    return {
        position: min(fact_ids, key=lambda fact_id: (written_as[fact_id], fact_id))
        for position, fact_ids in held.items()
        if fact_ids
    }


def _is_rare(skill: CountedSkill, open_postings: int) -> bool:
    return skill.open_count is not None and skill.open_count < open_postings * RARE_SKILL_SHARE
