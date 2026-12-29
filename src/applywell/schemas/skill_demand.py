"""What the jobs for a person ask for and the confirmed profile does not show."""

from typing import Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

type LearnableKind = Literal["skill", "certificate", "language"]
type SkillPlan = Literal["learn", "not_for_me"]

LEARNABLE_KINDS: Final[tuple[LearnableKind, ...]] = ("skill", "certificate", "language")
PLANNED_NAME_MAX_LENGTH: Final = 200


class SkillDemandModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class AskingJob(SkillDemandModel):
    """A job that asks for the skill, in its own words."""

    job_id: UUID
    title: str
    company: str | None
    evidence: str
    is_required: bool
    has_alternatives: bool
    """Something else that it names, or something similar, would do too."""


class WantedSkill(SkillDemandModel):
    name: str = Field(min_length=1)
    """As most of the jobs write it."""
    kind: LearnableKind
    jobs: tuple[AskingJob, ...] = Field(min_length=1)
    """The best jobs first."""
    only_thing_missing: int = Field(ge=0)
    """In how many of the jobs the profile shows everything else that they require."""
    near: tuple[str, ...] = Field(default=(), repr=False)
    """What the profile holds that comes near it."""


class PlannedSkill(SkillDemandModel):
    name: str = Field(min_length=1, max_length=PLANNED_NAME_MAX_LENGTH, repr=False)
    kind: LearnableKind
    plan: SkillPlan


class PlannedDemand(SkillDemandModel):
    skill: PlannedSkill = Field(repr=False)
    asked_by: int = Field(ge=0)
    """How many of the jobs ask for it now."""


class SkillDemand(SkillDemandModel):
    jobs_read: int = Field(ge=0)
    wanted: tuple[WantedSkill, ...]
    """The most useful, without those that the person has planned something for."""
    asked_often: tuple[str, ...] = Field(default=(), repr=False)
    """Every name that several jobs ask for, whatever the person has planned. The most useful come
    first."""
    planned: tuple[PlannedDemand, ...] = Field(default=(), repr=False)


class SkillPlanForm(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    name: str = Field(min_length=1, max_length=PLANNED_NAME_MAX_LENGTH, repr=False)
    kind: LearnableKind
    plan: SkillPlan | Literal["undecided"]
