from collections.abc import Mapping
from typing import Annotated, Final, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    ValidationInfo,
    field_validator,
    model_validator,
)

from applywell.schemas.experience import PostingExperience
from applywell.schemas.job_places import JobPlaces
from applywell.schemas.job_traits import JobTraits
from applywell.schemas.jobs import BoardOfAnyPlatform, JobPosting, Platform, RejectedPosting
from applywell.schemas.lever import LeverRegion
from applywell.schemas.workday import WorkdayCluster

_PLATFORMS_WITH_REGIONS: Final[Mapping[Platform, TypeAdapter[str]]] = {
    "lever": TypeAdapter(LeverRegion),
    "workday": TypeAdapter(WorkdayCluster),
}
CompanyName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class JobBoardModel(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True, extra="forbid")


class JobBoardAddress(JobBoardModel):
    platform: Platform
    name: BoardOfAnyPlatform
    region: LeverRegion | WorkdayCluster | None = None

    @field_validator("name")
    @classmethod
    def fold_case_where_the_platform_ignores_it(cls, name: str, info: ValidationInfo) -> str:
        return name if info.data.get("platform") in _PLATFORMS_WITH_REGIONS else name.lower()

    @model_validator(mode="after")
    def require_the_region_of_the_platform(self) -> Self:
        rule = _PLATFORMS_WITH_REGIONS.get(self.platform)
        if (rule is None) != (self.region is None):
            raise ValueError("only Lever and Workday boards have a region, and they need it")
        if rule is not None:
            rule.validate_python(self.region)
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
    unfinished: bool = False
    """Whether there is more to read on the board, soon."""

    @property
    def changes_open_postings(self) -> bool:
        return any((self.new, self.changed, self.closed, self.reopened))
