from enum import StrEnum
from uuid import UUID

from pydantic import Field

from applywell.schemas.profile_text import ProfileModel


class UncountedReason(StrEnum):
    NO_START_DATE = "no_start_date"
    NO_END_DATE = "no_end_date"
    STARTS_IN_FUTURE = "starts_in_future"


class UncountedJob(ProfileModel):
    fact_id: UUID
    reason: UncountedReason


class TimeWorked(ProfileModel):
    """What the counted jobs allow; jobs in `uncounted` are in neither bound."""

    fewest_months: int = Field(ge=0)
    most_months: int = Field(ge=0)
    counted: frozenset[UUID]
    uncounted: frozenset[UncountedJob]
