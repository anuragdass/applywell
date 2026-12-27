from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class _Row(BaseModel):
    model_config = ConfigDict(
        from_attributes=True, frozen=True, extra="forbid", hide_input_in_errors=True
    )


class StoredPosting(_Row):
    id: UUID
    external_id: str
    same_job_id: UUID
    title: str
    minimum_years: float | None
    description_digest: str


class GroupFounder(_Row):
    """The oldest stored posting of a group, open or closed."""

    id: UUID
    external_id: str
    same_job_id: UUID
    title: str
    minimum_years: float | None
    size: int = Field(ge=1)
