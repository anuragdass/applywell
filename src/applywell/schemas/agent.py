from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class AgentState(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    paused: bool
    updated_at: datetime


class WorkerStatus(StrEnum):
    STARTING = "starting"
    ONLINE = "online"
    OFFLINE = "offline"
