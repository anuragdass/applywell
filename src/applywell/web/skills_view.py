"""What the page of skills worth having shows. It never says that the person lacks a skill, only
that their profile does not show it."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Final, Literal
from urllib.parse import urlencode

from applywell.schemas.skill_demand import (
    AskingJob,
    LearnableKind,
    PlannedDemand,
    PlannedSkill,
    SkillDemand,
    WantedSkill,
)
from applywell.services.skill_demand import MOST_SHOWN
from applywell.web.career_page import ADD_PATH
from applywell.web.hidden_characters import clean_text
from applywell.web.job_paths import job_path
from applywell.web.journey import PROFILE_PATH
from applywell.web.reason import listed

type SkillState = Literal["open", "learn", "not_for_me", "taken_off"]

SKILLS_PATH: Final = f"{PROFILE_PATH}/skills"
ADD_SKILL_PATH: Final = f"{SKILLS_PATH}/add"
# Fewer say little about a whole field of work.
ENOUGH_JOBS_READ: Final = 20
EXAMPLES_AT_MOST: Final = 5
_ADDED_AS: Final[Mapping[LearnableKind, str]] = {
    "certificate": "certification",
    "language": "language",
}


@dataclass(frozen=True)
class Example:
    title: str
    company: str | None
    path: str
    quote: str
    note: str | None


@dataclass(frozen=True)
class SkillCard:
    name: str = field(repr=False)
    kind: LearnableKind
    state: SkillState
    asked: str
    notes: tuple[str, ...] = field(default=(), repr=False)
    examples: tuple[Example, ...] = ()

    @property
    def element_id(self) -> str:
        return f"skill-{sha256(self.name.encode()).hexdigest()[:16]}"

    @property
    def shown_name(self) -> str:
        return clean_text(self.name)

    @property
    def add_path(self) -> str:
        kind = _ADDED_AS.get(self.kind)
        path = ADD_SKILL_PATH if kind is None else ADD_PATH.format(kind=kind)
        return f"{path}?{urlencode({'name': self.shown_name})}"


@dataclass(frozen=True)
class SkillsPage:
    jobs_read: int
    basis: str
    open: tuple[SkillCard, ...]
    to_learn: tuple[SkillCard, ...]
    not_wanted: tuple[SkillCard, ...]
    covered: int
    seen: str
    """Another one when other skills are asked for, but not when the person plans one of them."""


def skills_page(demand: SkillDemand) -> SkillsPage:
    planned = tuple(map(_planned_card, demand.planned))
    covered = covered_by(demand)
    return SkillsPage(
        jobs_read=demand.jobs_read,
        basis=_basis(demand.jobs_read),
        open=tuple(map(_open_card, demand.wanted)),
        to_learn=tuple(card for card in planned if card.state == "learn"),
        not_wanted=tuple(card for card in planned if card.state == "not_for_me"),
        covered=covered,
        seen=skills_seen(demand, covered),
    )


def skills_seen(demand: SkillDemand, covered: int) -> str:
    """Of the first so many that are asked for, so that a plan for one of them changes nothing."""
    said = [str(bool(demand.jobs_read)), *sorted(demand.asked_often[:covered])]
    return sha256("\n".join(said).encode()).hexdigest()


def covered_by(demand: SkillDemand) -> int:
    """Up to which place the page speaks of what is asked for. To the end while it has room."""
    if len(demand.wanted) < MOST_SHOWN:
        return MOST_SHOWN + len(demand.asked_often)
    return demand.asked_often.index(demand.wanted[-1].name) + 1


def card_after(demand: SkillDemand, skill: PlannedSkill) -> SkillCard:
    """The card of a skill as it stands after a decision about it."""
    open_cards = (_open_card(one) for one in demand.wanted if one.name == skill.name)
    planned = (_planned_card(one) for one in demand.planned if one.skill.name == skill.name)
    gone = SkillCard(name=skill.name, kind=skill.kind, state="taken_off", asked="")
    [card, *_] = (*open_cards, *planned, gone)
    return card


def _basis(jobs_read: int) -> str:
    if jobs_read == 1:
        return "This comes from 1 job that fits you. More jobs are read every day."
    basis = f"This comes from the {jobs_read} jobs that fit you best and were read in full."
    return basis if jobs_read >= ENOUGH_JOBS_READ else f"{basis} With more of them it can change."


def _open_card(skill: WantedSkill) -> SkillCard:
    required = sum(job.is_required for job in skill.jobs)
    asked = f"{_asked_by(len(skill.jobs))}, {_required(required, len(skill.jobs))}."
    return SkillCard(
        name=skill.name,
        kind=skill.kind,
        state="open",
        asked=asked,
        notes=tuple(filter(None, (_alone(skill.only_thing_missing), _near(skill.near)))),
        examples=tuple(map(_example, skill.jobs[:EXAMPLES_AT_MOST])),
    )


def _planned_card(planned: PlannedDemand) -> SkillCard:
    asked = (
        f"{_asked_by(planned.asked_by)}."
        if planned.asked_by
        else "None of your best jobs asks for it now."
    )
    skill = planned.skill
    return SkillCard(name=skill.name, kind=skill.kind, state=skill.plan, asked=asked)


def _asked_by(jobs: int) -> str:
    return f"Asked for by {jobs} of your best jobs"


def _required(required: int, jobs: int) -> str:
    if not required:
        return "and none of them clearly requires it"
    if required == jobs:
        return "and all of them require it"
    return f"and {required} of them require{'s' if required == 1 else ''} it"


def _alone(jobs: int) -> str | None:
    if not jobs:
        return None
    where = "In 1 of them" if jobs == 1 else f"In {jobs} of them"
    return f"{where} it is the only required thing that your profile does not clearly show."


def _near(near: tuple[str, ...]) -> str | None:
    names = [f"“{name}”" for name in map(clean_text, near) if name]
    if not names:
        return None
    return f"Your profile has {listed(names)}, which may come near it."


def _example(job: AskingJob) -> Example:
    return Example(
        title=clean_text(job.title) or "Job without a title",
        company=clean_text(job.company or "") or None,
        path=job_path(job.job_id),
        quote=clean_text(job.evidence),
        note="Something else would do in its place." if job.has_alternatives else None,
    )
