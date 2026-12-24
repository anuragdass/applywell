import asyncio
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent

from applywell.db.events import events_resuming_after, latest_event_id
from applywell.web.context import AppContext
from applywell.web.cookies import session_token
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.live.broker import LiveMessage, Subscription

MAX_EVENT_ID_DIGITS = 18

router = APIRouter()


@dataclass(frozen=True)
class LiveStream:
    expires_at: datetime
    subscription: Subscription
    resume_id: int | None
    backlog: list[LiveMessage]


def parse_event_id(value: str) -> int | None:
    if value.isascii() and value.isdigit() and len(value) <= MAX_EVENT_ID_DIGITS:
        return int(value)
    return None


async def missed_messages(
    context: AppContext, account_id: UUID, first_connection: bool, resume_id: int | None
) -> list[LiveMessage]:
    async with context.database.unit_of_work() as session:
        if first_connection:
            return [LiveMessage(event="ready", id=await latest_event_id(session, account_id))]
        missed = (
            None
            if resume_id is None
            else await events_resuming_after(session, account_id, resume_id)
        )
        if missed is None:
            return [LiveMessage(event="refresh", id=await latest_event_id(session, account_id))]
        return [LiveMessage(event="state", id=event.id) for event in missed]


async def session_has_ended(context: AppContext, request: Request) -> bool:
    token = session_token(request)
    return token is None or await context.accounts.find_session(token) is None


async def open_live_stream(
    request: Request,
    context: Context,
    session: CurrentSession,
    last_event_id: Annotated[str | None, Header()] = None,
) -> AsyncGenerator[LiveStream]:
    subscription = context.broker.subscribe(session.session)
    try:
        # A sign-out between the middleware's lookup and the subscription could not close it.
        if await session_has_ended(context, request):
            raise HTTPException(status_code=401)
        resume_id = None if last_event_id is None else parse_event_id(last_event_id)
        backlog: list[LiveMessage] = []
        # Without a listener the database may be away, and connecting sends every stream a refresh.
        if context.listener.connected.is_set():
            backlog = await missed_messages(
                context, session.account.id, last_event_id is None, resume_id
            )
        yield LiveStream(session.session.expires_at, subscription, resume_id, backlog)
    finally:
        context.broker.unsubscribe(subscription)


def server_sent(message: LiveMessage) -> ServerSentEvent:
    event_id = None if message.id is None else str(message.id)
    return ServerSentEvent(event=message.event, id=event_id, raw_data=message.event)


@router.get("/events", response_class=EventSourceResponse)
async def stream_events(
    stream: Annotated[LiveStream, Depends(open_live_stream)],
) -> AsyncGenerator[ServerSentEvent]:
    sent_id = -1 if stream.resume_id is None else stream.resume_id
    for message in stream.backlog:
        sent_id = message.id if message.id is not None else sent_id
        yield server_sent(message)
    while True:
        remaining = (stream.expires_at - datetime.now(UTC)).total_seconds()
        try:
            message = await asyncio.wait_for(stream.subscription.receive(), max(remaining, 0))
        except TimeoutError:
            yield server_sent(LiveMessage(event="session-expired"))
            return
        except asyncio.QueueShutDown:
            return
        if message.id is not None:
            # A refresh may carry a lower id: the ids restart when the database is restored.
            if message.id <= sent_id and message.event != "refresh":
                continue
            sent_id = message.id
        yield server_sent(message)
