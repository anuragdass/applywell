from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class AgentStateChanged(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    paused: bool


type EventKind = Literal["agent_state_changed"]


class Event(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True, hide_input_in_errors=True)

    id: int
    account_id: UUID
    kind: EventKind
    created_at: datetime
    payload: AgentStateChanged
