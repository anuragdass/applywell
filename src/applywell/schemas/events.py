from datetime import datetime
from typing import Annotated, ClassVar, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

type EventKind = Literal[
    "agent_state_changed",
    "resume_changed",
    "profile_changed",
    "applications_changed",
    "jobs_changed",
]


class _Payload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: ClassVar[EventKind]


class AgentStateChanged(_Payload):
    kind: ClassVar[EventKind] = "agent_state_changed"

    paused: bool


class ResumeChanged(_Payload):
    kind: ClassVar[EventKind] = "resume_changed"


class ProfileChanged(_Payload):
    kind: ClassVar[EventKind] = "profile_changed"


class ApplicationsChanged(_Payload):
    kind: ClassVar[EventKind] = "applications_changed"


class JobsChanged(_Payload):
    kind: ClassVar[EventKind] = "jobs_changed"


type EventPayload = (
    AgentStateChanged | ResumeChanged | ProfileChanged | ApplicationsChanged | JobsChanged
)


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


class ProfileEvent(_RecordedEvent):
    kind: Literal["profile_changed"]
    payload: ProfileChanged


class ApplicationsEvent(_RecordedEvent):
    kind: Literal["applications_changed"]
    payload: ApplicationsChanged


class JobsEvent(_RecordedEvent):
    kind: Literal["jobs_changed"]
    payload: JobsChanged


type Event = AgentStateEvent | ResumeEvent | ProfileEvent | ApplicationsEvent | JobsEvent

EVENT: TypeAdapter[Event] = TypeAdapter(
    Annotated[
        AgentStateEvent | ResumeEvent | ProfileEvent | ApplicationsEvent | JobsEvent,
        Field(discriminator="kind"),
    ]
)
