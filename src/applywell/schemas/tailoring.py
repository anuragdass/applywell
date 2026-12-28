"""A resume fitted to one job: another order, and points in other words."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class _Part(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class Rewording(_Part):
    job_id: UUID
    """The confirmed job that the point belongs to."""
    original: str = Field(repr=False, min_length=1)
    text: str = Field(repr=False, min_length=1)
    wanted: bool = True
    """False when the person prefers their own words."""


class Tailoring(_Part):
    first_points: tuple[tuple[UUID, str], ...] = Field(default=(), repr=False)
    """The points to show first within their jobs, each with the job it belongs to."""
    first_skills: tuple[UUID, ...] = ()
    rewordings: tuple[Rewording, ...] = ()
