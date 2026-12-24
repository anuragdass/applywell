from pydantic import AwareDatetime, BaseModel, ConfigDict, JsonValue
from pydantic.alias_generators import to_camel

from applywell.schemas.jobs import ExternalId, HttpsUrl


class AshbyModel(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True, alias_generator=to_camel)


class AshbyVisibility(AshbyModel):
    is_listed: bool


class AshbySecondaryLocation(AshbyModel):
    location: str | None = None


class AshbyJob(AshbyVisibility):
    id: ExternalId
    title: str
    job_url: HttpsUrl
    location: str | None = None
    secondary_locations: tuple[AshbySecondaryLocation, ...] | None = None
    workplace_type: str | None = None
    is_remote: bool | None = None
    description_html: str | None = None
    description_plain: str | None = None
    published_at: AwareDatetime | None = None


class AshbyBoard(AshbyModel):
    jobs: tuple[JsonValue, ...]
