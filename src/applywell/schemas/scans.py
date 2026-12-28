from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

# The longest name a host can have.
RECIPIENT_MAX_LENGTH = 253


class ScanReading(BaseModel):
    """How a scanned resume can be read here, and whether the person allowed it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    recipient: str = Field(min_length=1, max_length=RECIPIENT_MAX_LENGTH)
    max_pages: int = Field(ge=1)
    allowed: bool


class ScanToRead(BaseModel):
    """The stored resume a person was shown, and who they were told would receive its pictures."""

    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    resume_id: UUID
    uploaded_at: AwareDatetime
    recipient: str = Field(max_length=RECIPIENT_MAX_LENGTH)
