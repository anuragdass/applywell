"""What speaks for and against a job. Skills and roles are personal data."""

from typing import Literal
from uuid import UUID

from pydantic import Field

from applywell.schemas.experience import NOT_READ, ExperienceModel, ExperienceState
from applywell.schemas.job_traits import PreferenceMismatch
from applywell.schemas.jobs import Workplace
from applywell.schemas.profile import Level
from applywell.schemas.requirement_fit import AnsweredRequirement

type YearsComparison = Literal["met", "short", "unknown"]


class PostingSignals(ExperienceModel):
    """What a posting holds that can be set against a person. Positions are those of the roles
    and of the stored skills of the account."""

    posting_id: UUID
    role_position: int | None = Field(repr=False)
    skill_positions: tuple[int, ...] = Field(repr=False)
    experience_state: ExperienceState | Literal["unread"] = NOT_READ
    minimum_years: float | None
    evidence: str | None
    stated_levels: tuple[Level, ...] = ()
    stated_workplaces: tuple[Workplace, ...] = ()
    level_accepted: bool = True
    workplace_accepted: bool = True
    city_accepted: bool = True


class YearsAsked(ExperienceModel):
    minimum_years: float
    evidence: str
    comparison: YearsComparison
    months_worked: int = Field(repr=False)
    """The fewest it can be where the years are met, else the most."""
    worked_exactly: bool = Field(repr=False)


class ComparedRequirement(ExperienceModel):
    answered: AnsweredRequirement
    near: tuple[str, ...] = Field(default=(), repr=False)
    """What the facts that show it, or come near it, are called."""


class ReadRequirements(ExperienceModel):
    """What the AI read in the posting. Names that only its duties use are left out."""

    compared: tuple[ComparedRequirement, ...]
    partly_read: bool


class JobFit(ExperienceModel):
    role: str | None = Field(default=None, repr=False)
    skills: tuple[str, ...] = Field(default=(), repr=False)
    """The confirmed skills the posting names, those that few postings name first."""
    years: YearsAsked | None = None
    years_unclear: bool = False
    mismatch: PreferenceMismatch = PreferenceMismatch()
    requirements: ReadRequirements | None = None
    """None while the posting has not been read in full."""
