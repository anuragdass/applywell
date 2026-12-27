from typing import Annotated, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationInfo,
    field_validator,
    model_validator,
)

from applywell.schemas.experience import PostingExperience
from applywell.schemas.job_places import JobPlaces
from applywell.schemas.job_traits import JobTraits
from applywell.schemas.jobs import BoardName, JobPosting, Platform, RejectedPosting
from applywell.schemas.lever import LeverRegion

CompanyName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class JobBoardModel(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True, extra="forbid")


class JobBoardAddress(JobBoardModel):
    platform: Platform
    name: BoardName
    region: LeverRegion | None = None

    @field_validator("name")
    @classmethod
    def fold_case_where_the_platform_ignores_it(cls, name: str, info: ValidationInfo) -> str:
        return name if info.data.get("platform") == "lever" else name.lower()

    @model_validator(mode="after")
    def require_a_region_for_lever_only(self) -> Self:
        if (self.platform == "lever") != (self.region is not None):
            raise ValueError("a Lever board has a region and no other board has one")
        return self


class JobBoard(JobBoardAddress):
    id: UUID
    company: CompanyName | None


class BoardRead(JobBoardModel):
    board: JobBoard
    started_at: AwareDatetime


class BoardClaim(JobBoardModel):
    board_id: UUID
    leased_until: AwareDatetime
    attempt: int = Field(ge=1)


class ReadPosting(JobBoardModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    posting: JobPosting
    places: JobPlaces
    experience: PostingExperience
    traits: JobTraits


class ReadListing(JobBoardModel):
    postings: tuple[ReadPosting, ...]
    rejected: tuple[RejectedPosting, ...]


class RefreshSummary(JobBoardModel):
    new: int = Field(default=0, ge=0)
    changed: int = Field(default=0, ge=0)
    closed: int = Field(default=0, ge=0)
    reopened: int = Field(default=0, ge=0)
    rejected: int = Field(ge=0)
    superseded: bool = False

    @property
    def changes_open_postings(self) -> bool:
        return any((self.new, self.changed, self.closed, self.reopened))
