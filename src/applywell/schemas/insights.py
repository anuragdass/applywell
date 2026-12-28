"""What the applications of a person add up to."""

from collections.abc import Mapping
from datetime import date
from typing import Final, Literal, get_args
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from applywell.schemas.jobs import Platform
from applywell.schemas.profile import Market
from applywell.schemas.submission_states import Stop, StopReason, SubmissionState

type AppliedBy = Literal["approved", "autopilot", "by_hand"]
type ShownByProfile = Literal["everything", "all_but_one", "less", "unknown"]

SHOWN_BY_PROFILE: Final[tuple[ShownByProfile, ...]] = get_args(ShownByProfile.__value__)


class InsightModel(BaseModel):
    model_config = ConfigDict(
        frozen=True, extra="forbid", from_attributes=True, hide_input_in_errors=True
    )


class EndedSubmission(InsightModel):
    posting_id: UUID
    state: SubmissionState
    by_agent: bool
    ended_at: AwareDatetime
    stop: Stop | None
    platform: Platform
    markets: frozenset[Market]


class SkillCount(InsightModel):
    name: str
    jobs: int = Field(ge=1)


class Insights(InsightModel):
    applied: int = Field(ge=0)
    unconfirmed: int = Field(ge=0)
    stops: Mapping[StopReason, int]
    """How many could not be sent, by the reason."""
    weeks: Mapping[date, int]
    """Applied to in each of the last weeks, by its Monday, from the first with any."""
    platforms: Mapping[Platform, int]
    markets: Mapping[frozenset[Market], int]
    applied_by: Mapping[AppliedBy, int]
    shown_by_profile: Mapping[ShownByProfile, int]
    """How much of what the jobs require the profile shows as it is now."""
    skills: tuple[SkillCount, ...] = ()
    """What the best open jobs ask for and the profile does not show."""
