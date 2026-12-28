from datetime import date
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, JsonValue, StringConstraints

WorkdayBoardName = Annotated[
    str, StringConstraints(pattern=r"^[a-z0-9_-]+/[A-Za-z0-9_-]+$", max_length=100)
]
"""The employer's tenant and the name of its career site."""
WorkdayCluster = Annotated[str, StringConstraints(pattern=r"^wd[0-9]{1,3}$")]


def _without_dot_segments(path: str) -> str:
    if any(segment in {".", ".."} for segment in path.split("/")):
        raise ValueError("the path leads elsewhere")
    return path


WorkdayJobPath = Annotated[
    str,
    StringConstraints(pattern=r"^/job(/[^/?#\\\s\x00]+)+$", max_length=1500),
    AfterValidator(_without_dot_segments),
]


class WorkdayModel(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)


class WorkdayFacet(WorkdayModel):
    """A filter, a group of filters, or one value of a filter."""

    parameter: str | None = Field(default=None, alias="facetParameter")
    id: str | None = None
    values: tuple[WorkdayFacet, ...] = ()


class WorkdayPage(WorkdayModel):
    total: int = Field(ge=0)
    """Only true on the first page. Some sites answer 0 on the others."""
    postings: tuple[JsonValue, ...] = Field(alias="jobPostings")
    facets: tuple[WorkdayFacet, ...] = ()


class WorkdayListed(WorkdayModel):
    path: WorkdayJobPath = Field(alias="externalPath")


class WorkdayCountry(WorkdayModel):
    name: str = Field(alias="descriptor")


class WorkdayPosting(WorkdayModel):
    title: str
    description: str = Field(alias="jobDescription")
    location: str | None = None
    additional_locations: tuple[str, ...] = Field(default=(), alias="additionalLocations")
    country: WorkdayCountry | None = None
    remote_type: str | None = Field(default=None, alias="remoteType")
    start_date: date | None = Field(default=None, alias="startDate")
    posted: bool = True
    can_apply: bool = Field(default=True, alias="canApply")


class WorkdayJob(WorkdayModel):
    posting: WorkdayPosting = Field(alias="jobPostingInfo")
