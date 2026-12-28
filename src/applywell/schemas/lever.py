from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    RootModel,
    StrictInt,
    StringConstraints,
)

from applywell.schemas.jobs import ExternalId, HttpsUrl

type LeverRegion = Literal["global", "eu"]

_LAST_MILLISECOND_OF_YEAR_9999 = 253_402_300_799_999

LeverSiteName = Annotated[
    str, StringConstraints(pattern=r"^\.*[A-Za-z0-9_-][A-Za-z0-9_.-]*$", max_length=100)
]
LeverJobId = Annotated[
    str, StringConstraints(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
]
EpochMilliseconds = Annotated[StrictInt, Field(ge=0, le=_LAST_MILLISECOND_OF_YEAR_9999)]


class LeverModel(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)


class LeverCategories(LeverModel):
    location: str | None = None
    all_locations: tuple[str, ...] | None = Field(default=None, alias="allLocations")


class LeverList(LeverModel):
    text: str | None = None
    content: str | None = None


class LeverPosting(LeverModel):
    id: ExternalId
    title: str = Field(alias="text")
    hosted_url: HttpsUrl = Field(alias="hostedUrl")
    categories: LeverCategories | None = None
    workplace_type: str | None = Field(default=None, alias="workplaceType")
    created_at: EpochMilliseconds | None = Field(default=None, alias="createdAt")
    description: str | None = None
    lists: tuple[LeverList, ...] | None = None
    salary_description: str | None = Field(default=None, alias="salaryDescription")
    additional: str | None = None


class LeverFeed(RootModel[tuple[JsonValue, ...]]):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)
