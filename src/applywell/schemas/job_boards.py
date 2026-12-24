from typing import Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from applywell.schemas.jobs import BoardName, Platform
from applywell.schemas.lever import LeverRegion


class JobBoardModel(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True, extra="forbid")


class JobBoardAddress(JobBoardModel):
    platform: Platform
    name: BoardName
    region: LeverRegion | None = None

    @model_validator(mode="after")
    def require_a_region_for_lever_only(self) -> Self:
        if (self.platform == "lever") != (self.region is not None):
            raise ValueError("a Lever board has a region and no other board has one")
        return self


class JobBoard(JobBoardAddress):
    id: UUID


class BoardRead(JobBoardModel):
    board: JobBoard
    started_at: AwareDatetime


class RefreshSummary(JobBoardModel):
    new: int = Field(default=0, ge=0)
    changed: int = Field(default=0, ge=0)
    closed: int = Field(default=0, ge=0)
    reopened: int = Field(default=0, ge=0)
    rejected: int = Field(ge=0)
    superseded: bool = False
