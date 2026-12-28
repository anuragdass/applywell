"""What the address of the page that checks a reading may carry."""

from enum import StrEnum
from typing import Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from applywell.schemas.stored_resumes import ResumeState

DIGEST_LENGTH: Final = 64
# What was already there is named up to here, and the rest only said to exist.
ALREADY_NAMED_MAX: Final = 3
NO_RESUME: Final = "none"

type ShownState = ResumeState | Literal["none"]


class Said(StrEnum):
    CONFIRMED = "confirmed"
    CONFIRMED_AT_ONCE = "confirmed_at_once"
    NOTHING_AT_ONCE = "nothing_at_once"
    CHANGED_SO_NOTHING = "changed_so_nothing"
    GONE = "gone"
    REMOVED = "removed"
    REPEATED = "repeated"
    UNREADABLE = "unreadable"
    CORRECTED = "corrected"
    ADDED = "added"


class _Query(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)


class CheckQuery(_Query):
    """What the last action did, for a browser that was sent back to the page."""

    said: Said | None = None
    of: UUID | None = None
    at: UUID | None = None
    had: tuple[UUID, ...] = Field(default=(), max_length=ALREADY_NAMED_MAX)
    more: bool = False


class NewsQuery(_Query):
    """What the open page shows and what it was last told."""

    seen: str = Field(max_length=DIGEST_LENGTH)
    state: ShownState
    told: str = Field(default="", max_length=2 * DIGEST_LENGTH)
