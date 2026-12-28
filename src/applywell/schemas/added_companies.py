from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, NonNegativeInt

from applywell.schemas.job_boards import CompanyName
from applywell.schemas.jobs import FeedFailure

type CompanyAddition = Literal["added", "already_added", "already_watched"]
type CompanyRemoval = Literal["removed", "watched_for_others", "gone"]


class AddedCompany(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True, extra="forbid")

    board_id: UUID
    company: CompanyName
    last_checked_at: AwareDatetime | None
    last_succeeded_at: AwareDatetime | None
    last_failure: FeedFailure | None
    open_jobs: NonNegativeInt
    in_countries: NonNegativeInt


class WatchedCompanies(BaseModel):
    """What one person added, and the companies that everybody starts with."""

    model_config = ConfigDict(frozen=True)

    added: tuple[AddedCompany, ...]
    from_the_start: tuple[CompanyName, ...]
