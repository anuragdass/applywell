from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, JsonValue, StringConstraints

from applywell.schemas.jobs import HttpsUrl, NumericId

GreenhouseBoardName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]+$", max_length=100)]


class GreenhouseModel(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)


class GreenhouseLocation(GreenhouseModel):
    name: str | None = None


class GreenhouseJob(GreenhouseModel):
    id: NumericId
    title: str
    absolute_url: HttpsUrl
    location: GreenhouseLocation | None = None
    company_name: str | None = None
    content: str | None = None
    first_published: AwareDatetime | None = None
    updated_at: AwareDatetime | None = None


class GreenhouseBoard(GreenhouseModel):
    jobs: tuple[JsonValue, ...]
