import asyncio
from typing import Literal, assert_never
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from applywell.schemas.accounts import AccountSession
from applywell.schemas.events import (
    AgentStateEvent,
    ApplicationsEvent,
    Event,
    JobsEvent,
    ProfileEvent,
    ResumeEvent,
)

type LiveEventName = Literal[
    "ready",
    "state",
    "resume",
    "profile",
    "applications",
    "jobs",
    "worker",
    "refresh",
    "session-expired",
]


class LiveMessage(BaseModel):
    model_config = ConfigDict(frozen=True)

    event: LiveEventName
    id: int | None = None


def message_for(event: Event) -> LiveMessage:
    name: LiveEventName
    match event:
        case AgentStateEvent():
            name = "state"
        case ResumeEvent():
            name = "resume"
        case ProfileEvent():
            name = "profile"
        case ApplicationsEvent():
            name = "applications"
        case JobsEvent():
            name = "jobs"
        case _:
            assert_never(event)
    return LiveMessage(event=name, id=event.id)


class Subscription:
    def __init__(self, session: AccountSession | None, queue_size: int) -> None:
        self.session = session
        self._queue: asyncio.Queue[LiveMessage] = asyncio.Queue(queue_size)

    async def receive(self) -> LiveMessage:
        return await self._queue.get()

    def offer(self, message: LiveMessage) -> bool:
        try:
            self._queue.put_nowait(message)
        except asyncio.QueueFull:
            return False
        return True

    def close(self) -> None:
        self._queue.shutdown(immediate=True)


class Broker:
    def __init__(self, queue_size: int) -> None:
        self._queue_size = queue_size
        self._subscriptions: set[Subscription] = set()
        self._closed = False

    @property
    def subscriber_count(self) -> int:
        return len(self._subscriptions)

    def subscribe(self, session: AccountSession | None) -> Subscription:
        subscription = Subscription(session, self._queue_size)
        if self._closed:
            subscription.close()
        else:
            self._subscriptions.add(subscription)
        return subscription

    def unsubscribe(self, subscription: Subscription) -> None:
        self._subscriptions.discard(subscription)

    def publish(self, account_id: UUID, message: LiveMessage) -> None:
        for subscription in tuple(self._subscriptions):
            if subscription.session and subscription.session.account_id == account_id:
                self._offer(subscription, message)

    def publish_to_everyone(
        self, event: Literal["worker", "refresh"], event_id: int | None = None
    ) -> None:
        message = LiveMessage(event=event, id=event_id)
        for subscription in tuple(self._subscriptions):
            self._offer(subscription, message)

    def close_session(self, session_id: UUID) -> None:
        for subscription in tuple(self._subscriptions):
            if subscription.session and subscription.session.id == session_id:
                self._drop(subscription)

    def close_other_sessions(self, kept: AccountSession) -> None:
        for subscription in tuple(self._subscriptions):
            session = subscription.session
            if session and session.account_id == kept.account_id and session.id != kept.id:
                self._drop(subscription)

    def close_account(self, account_id: UUID) -> None:
        for subscription in tuple(self._subscriptions):
            if subscription.session and subscription.session.account_id == account_id:
                self._drop(subscription)

    def close(self) -> None:
        self._closed = True
        for subscription in tuple(self._subscriptions):
            self._drop(subscription)

    def _offer(self, subscription: Subscription, message: LiveMessage) -> None:
        if not subscription.offer(message):
            self._drop(subscription)

    def _drop(self, subscription: Subscription) -> None:
        subscription.close()
        self.unsubscribe(subscription)
