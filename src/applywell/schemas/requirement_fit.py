"""How a posting's requirements stand against the confirmed facts of a person."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from applywell.schemas.requirements import PostingRequirements, Requirement, RequirementModel

type Standing = Literal["met", "short", "not_found", "unclear"]
"""`met` and `short` are shown by confirmed facts: that they satisfy the requirement, or that they
are below it. `not_found` says only that the profile does not mention it, never that the person
lacks it. `unclear` is what the words or the facts leave open."""


class AnsweredRequirement(RequirementModel):
    requirement: Requirement
    standing: Standing
    fact_ids: tuple[UUID, ...] = ()
    """The facts that show it, or that come near where it is unclear."""
    years_short: float | None = Field(default=None, gt=0, repr=False)


class PostingsToCompare(RequirementModel):
    profile_key: str
    """Stands for the confirmed facts that they are to be compared with."""
    readings: dict[str, PostingRequirements] = Field(min_length=1, repr=False)
    """By the key of their text."""


class _Table(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class DegreeLevels(_Table):
    """Ways to write each level of education, from the lowest to the highest."""

    school: tuple[str, ...] = Field(min_length=1)
    diploma: tuple[str, ...] = Field(min_length=1)
    bachelor: tuple[str, ...] = Field(min_length=1)
    master: tuple[str, ...] = Field(min_length=1)
    doctorate: tuple[str, ...] = Field(min_length=1)
    unnamed: tuple[str, ...] = Field(min_length=1)

    def lowest_first(self) -> tuple[tuple[str, ...], ...]:
        return self.school, self.diploma, self.bachelor, self.master, self.doctorate


class WorkPermission(_Table):
    asks: tuple[str, ...] = Field(min_length=1)
    us: tuple[str, ...] = Field(min_length=1)
    india: tuple[str, ...] = Field(min_length=1)
    more_than_permission: tuple[str, ...] = Field(min_length=1)
    sponsor: tuple[str, ...] = Field(min_length=1)
    refusing: tuple[str, ...] = Field(min_length=1)


class RequirementWords(_Table):
    degrees: DegreeLevels
    around_a_field: tuple[str, ...] = Field(min_length=1)
    around_a_certificate: tuple[str, ...] = Field(min_length=1)
    around_a_language: tuple[str, ...] = Field(min_length=1)
    little_of_a_language: tuple[str, ...] = Field(min_length=1)
    general_experience: tuple[str, ...] = Field(min_length=1)
    broad_fields: tuple[str, ...] = Field(min_length=1)
    work_permission: WorkPermission
