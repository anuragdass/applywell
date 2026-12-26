from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from applywell.schemas.job_decisions import JobState
from applywell.schemas.jobs import FeedMoment, HttpsUrl, Workplace


class OpenJobsPosition(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    list_name: Literal["open_jobs"]
    listed_at: FeedMoment
    job_id: UUID


class JobSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    id: UUID
    title: str
    company: str | None
    places: tuple[str, ...]
    place_unclear: bool
    workplace: Workplace | None
    published_at: AwareDatetime | None
    url: HttpsUrl


class ListedJob(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    job: JobSummary
    position: OpenJobsPosition


class AccountJob(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    job: JobSummary
    state: JobState


class OpenJobsPage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    jobs: tuple[JobSummary, ...]
    total: int = Field(ge=0)
    next_cursor: str | None
