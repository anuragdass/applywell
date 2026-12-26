from datetime import datetime
from typing import Annotated, ClassVar, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

type EventKind = Literal["agent_state_changed", "resume_changed"]


class _Payload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: ClassVar[EventKind]


class AgentStateChanged(_Payload):
    kind: ClassVar[EventKind] = "agent_state_changed"

    paused: bool


class ResumeChanged(_Payload):
    kind: ClassVar[EventKind] = "resume_changed"


type EventPayload = AgentStateChanged | ResumeChanged


class _RecordedEvent(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True, hide_input_in_errors=True)

    id: int
    account_id: UUID
    created_at: datetime


class AgentStateEvent(_RecordedEvent):
    kind: Literal["agent_state_changed"]
    payload: AgentStateChanged


class ResumeEvent(_RecordedEvent):
    kind: Literal["resume_changed"]
    payload: ResumeChanged


type Event = AgentStateEvent | ResumeEvent

EVENT: TypeAdapter[Event] = TypeAdapter(
    Annotated[AgentStateEvent | ResumeEvent, Field(discriminator="kind")]
)
