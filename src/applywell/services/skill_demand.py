"""Which skills the best jobs of a person ask for and the confirmed profile does not show."""

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Final
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.profile_facts import list_confirmed_facts
from applywell.db.skill_plans import list_skill_plans
from applywell.schemas.job_fit import ComparedRequirement, JobFit
from applywell.schemas.open_jobs import ShownJob
from applywell.schemas.requirements import (
    Alternative,
    PostingRequirements,
    Requirement,
    RequirementKind,
)
from applywell.schemas.skill_demand import (
    LEARNABLE_KINDS,
    AskingJob,
    LearnableKind,
    PlannedDemand,
    PlannedSkill,
    SkillDemand,
    WantedSkill,
)
from applywell.services.job_requirements import compare_with_profile
from applywell.services.open_jobs import read_best_fits
from applywell.services.skill_names import Skill
from applywell.services.skill_search import read_vocabulary

# What a single job asks for says more about that job than about the person's field.
FEWEST_JOBS: Final = 2
MOST_SHOWN: Final = 30
_LEARNABLE: Final[Mapping[RequirementKind, LearnableKind]] = {it: it for it in LEARNABLE_KINDS}

type _Thing = frozenset[Skill]
"""What a name means, however it is spelled."""
type _Name = tuple[RequirementKind, str]


@dataclass(frozen=True, slots=True)
class _Asked:
    """One name in one job."""

    kind: RequirementKind
    name: str
    job: AskingJob
    is_only_thing_missing: bool


@dataclass(frozen=True, slots=True)
class _NotShown:
    """What the profile does not clearly show."""

    asked: tuple[_Asked, ...]
    planned: tuple[PlannedSkill, ...] = field(repr=False)
    near: Mapping[_Name, tuple[str, ...]] = field(repr=False)
    """What the profile holds that comes near each name."""
    things: Mapping[str, _Thing]


async def read_skill_demand(
    account_id: UUID, *, today: date, database: Database, settings: Settings
) -> SkillDemand:
    best = await read_best_fits(
        account_id,
        today=today,
        # The AI reads no others for this person.
        limit=settings.posting_reading_jobs_per_account,
        database=database,
    )
    asked = tuple(one for job in best for one in _open_names(job))
    async with database.consistent_reads() as session:
        found = await _read_not_shown(session, account_id, asked, today)
    groups = _grouped(found)
    wanted = {thing: _wanted(thing, group, found) for thing, group in groups.items()}
    planned_things = [found.things[one.name] for one in found.planned]
    return SkillDemand(
        jobs_read=sum(job.fit.requirements is not None for job in best),
        wanted=_most_useful(
            one
            for thing, one in wanted.items()
            if not any(thing <= planned for planned in planned_things)
        ),
        asked_often=frozenset(one.name for one in wanted.values() if _is_asked_often(one)),
        planned=tuple(
            PlannedDemand(skill=one, asked_by=_count_jobs(groups, planned))
            for one, planned in zip(found.planned, planned_things, strict=True)
        ),
    )


async def _read_not_shown(
    session: AsyncSession, account_id: UUID, asked: Sequence[_Asked], today: date
) -> _NotShown:
    planned = await list_skill_plans(session, account_id)
    names: tuple[_Name, ...] = tuple(
        dict.fromkeys(
            (*((one.kind, one.name) for one in asked), *((one.kind, one.name) for one in planned))
        )
    )
    confirmed = await list_confirmed_facts(session, account_id)
    [answers] = await compare_with_profile(session, [_each_alone(names)], confirmed, today)
    vocabulary = await read_vocabulary(session, tuple(dict.fromkeys(name for _, name in names)))
    near = {
        name: answer.near
        for name, answer in zip(names, answers, strict=True)
        if answer.answered.standing != "met"
    }
    return _NotShown(
        asked=tuple(one for one in asked if (one.kind, one.name) in near),
        planned=tuple(one for one in planned if (one.kind, one.name) in near),
        near=near,
        things={
            name: frozenset(meaning.skill for meaning in vocabulary.meanings(name))
            for _, name in names
        },
    )


def _open_names(found: ShownJob) -> Iterator[_Asked]:
    """Every name in what the job asks for and the profile does not clearly show."""
    read = found.fit.requirements
    if read is None:
        return
    missing = [one for one in read.compared if one.answered.standing != "met"]
    only = _only_requirement_missing(found.fit, missing)
    for one in missing:
        requirement = one.answered.requirement
        job = AskingJob(
            job_id=found.job.id,
            title=found.job.title,
            company=found.job.company,
            evidence=requirement.evidence,
            is_required=requirement.strength == "must",
            has_alternatives=len(requirement.any_of) > 1 or requirement.others_accepted,
        )
        for alternative in requirement.any_of:
            if alternative.name is not None:
                yield _Asked(requirement.kind, alternative.name, job, one is only)


def _only_requirement_missing(
    fit: JobFit, missing: Sequence[ComparedRequirement]
) -> ComparedRequirement | None:
    if fit.requirements is None or fit.requirements.partly_read or fit.years_unclear:
        return None
    if fit.years is not None and fit.years.comparison != "met":
        return None
    required = [one for one in missing if one.answered.requirement.strength == "must"]
    return required[0] if len(required) == 1 else None


def _each_alone(names: Iterable[_Name]) -> PostingRequirements:
    """Each name as if it were asked for by itself and for no length of time."""
    return PostingRequirements(
        requirements=tuple(
            Requirement(
                kind=kind,
                strength="must",
                any_of=(Alternative(name=name, years=None),),
                others_accepted=False,
                evidence=name,
            )
            for kind, name in names
        ),
        dropped=(),
        instructions_found=False,
        partly_read=False,
    )


def _grouped(found: _NotShown) -> dict[_Thing, list[_Asked]]:
    """By what is meant. A name of several things, as in "Docker/Kubernetes", counts for each of
    them that other jobs name alone."""
    learnable = {found.things[one.name] for one in found.asked if one.kind in _LEARNABLE}
    groups: dict[_Thing, list[_Asked]] = {}
    for one in found.asked:
        thing = found.things[one.name]
        alone = [part for skill in thing if (part := frozenset({skill})) in learnable]
        for meant in alone or ([thing] if thing in learnable else []):
            groups.setdefault(meant, []).append(one)
    return groups


def _wanted(thing: _Thing, group: Sequence[_Asked], found: _NotShown) -> WantedSkill:
    jobs: dict[UUID, AskingJob] = {}
    for one in group:
        known = jobs.get(one.job.job_id)
        if known is None or (one.job.is_required and not known.is_required):
            jobs[one.job.job_id] = one.job
    names = Counter(
        (kind, one.name)
        for one in group
        if (kind := _LEARNABLE.get(one.kind)) and found.things[one.name] == thing
    )
    [((kind, name), _)] = names.most_common(1)
    return WantedSkill(
        name=name,
        kind=kind,
        jobs=tuple(jobs.values()),
        only_thing_missing=len({one.job.job_id for one in group if one.is_only_thing_missing}),
        near=tuple(dict.fromkeys(it for one in group for it in found.near[one.kind, one.name])),
    )


def _most_useful(wanted: Iterable[WantedSkill]) -> tuple[WantedSkill, ...]:
    asked_often = filter(_is_asked_often, wanted)
    return tuple(sorted(asked_often, key=_usefulness, reverse=True)[:MOST_SHOWN])


def _is_asked_often(skill: WantedSkill) -> bool:
    return len(skill.jobs) >= FEWEST_JOBS


def _usefulness(skill: WantedSkill) -> tuple[int, int, int]:
    required = sum(job.is_required for job in skill.jobs)
    return skill.only_thing_missing, required, len(skill.jobs)


def _count_jobs(groups: Mapping[_Thing, Sequence[_Asked]], planned: _Thing) -> int:
    return len(
        {one.job.job_id for thing, group in groups.items() if thing <= planned for one in group}
    )
