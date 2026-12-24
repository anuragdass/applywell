from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class UserSession(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    expires_at: AwareDatetime
