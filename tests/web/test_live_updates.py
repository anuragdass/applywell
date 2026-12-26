import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Self
from uuid import UUID, uuid4

import httpx2
import pytest
from sqlalchemy import func, select, text

from applywell.db.agent_state import set_paused
from applywell.db.connection import Database
from applywell.db.events import prune_events, send_heartbeat
from applywell.db.models import AccountSessionRecord
from applywell.schemas.accounts import AccountSession
from applywell.web.context import LISTENER_APPLICATION_NAME
from applywell.web.live.broker import Broker, LiveMessage
from applywell.web.routes import events as events_routes
from tests.conftest import eventually, expire_sessions
from tests.web.conftest import RunningApp
from tests.web.sse import Received, server_sent_events


@asynccontextmanager
async def event_stream(
    client: httpx2.AsyncClient, last_event_id: str | None = None
) -> AsyncGenerator[AsyncIterator[Received]]:
    headers = {} if last_event_id is None else {"Last-Event-ID": last_event_id}
    async with client.stream("GET", "/events", headers=headers) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        yield server_sent_events(response)


async def next_event(events: AsyncIterator[Received]) -> Received:
    async with asyncio.timeout(10):
        return await anext(events)


async def run_out_the_sessions(app: RunningApp, monkeypatch: pytest.MonkeyPatch) -> None:
    async with app.context.database.unit_of_work() as session:
        expires_at = await session.scalar(select(func.max(AccountSessionRecord.expires_at)))
    assert isinstance(expires_at, datetime)
    await expire_sessions(app.context.database)
    # One second is left on the clock of the open streams, so that they time out while idle.
    ahead = expires_at - datetime.now(UTC) - timedelta(seconds=1)

    class NearTheEnd(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Self:
            return super().now(tz) + ahead

    monkeypatch.setattr(events_routes, "datetime", NearTheEnd)
    # An open stream reads the clock again only after it has sent something.
    app.context.broker.publish(await app.create_account(), LiveMessage(event="ready"))


async def change(database: Database, account_id: UUID, paused: bool) -> None:
    async with database.unit_of_work() as session:
        await set_paused(session, account_id, paused)


def account_session(account_id: UUID) -> AccountSession:
    now = datetime.now(UTC)
    return AccountSession(id=uuid4(), account_id=account_id, created_at=now, expires_at=now)


async def terminate_listener(database: Database) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = current_database() AND application_name = :name"
            ),
            {"name": LISTENER_APPLICATION_NAME},
        )


async def test_a_change_reaches_every_open_stream(app: RunningApp, database: Database) -> None:
    async with (
        app.signed_in_client() as (client, _),
        event_stream(client) as first,
        event_stream(client) as second,
    ):
        assert await next_event(first) == Received("ready", "0")
        assert await next_event(second) == Received("ready", "0")

        await change(database, await app.create_account(), True)

        assert await next_event(first) == Received("state", "1")
        assert await next_event(second) == Received("state", "1")


async def test_a_heartbeat_announces_a_returning_worker_without_an_id(
    app: RunningApp, database: Database
) -> None:
    async with app.signed_in_client() as (client, _), event_stream(client) as events:
        await next_event(events)

        async with database.unit_of_work() as session:
            await send_heartbeat(session)

        assert await next_event(events) == Received("worker", None)


async def test_a_reconnecting_client_receives_what_it_missed(
    app: RunningApp, database: Database
) -> None:
    account_id = await app.create_account()
    for paused in (True, False, True):
        await change(database, account_id, paused)
    async with app.signed_in_client() as (client, _), event_stream(client, "1") as events:
        assert await next_event(events) == Received("state", "2")
        assert await next_event(events) == Received("state", "3")


@pytest.mark.parametrize("last_event_id", ["0", "1", "99", "abc", "-1", "9" * 40])
async def test_an_unusable_last_event_id_asks_for_a_refresh(
    app: RunningApp, database: Database, last_event_id: str
) -> None:
    account_id = await app.create_account()
    for paused in (True, False, True):
        await change(database, account_id, paused)
    async with database.unit_of_work() as session:
        await prune_events(session, keep=1)
    async with app.signed_in_client() as (client, _), event_stream(client, last_event_id) as events:
        assert await next_event(events) == Received("refresh", "3")


async def test_a_stream_ends_when_its_session_expires(
    app: RunningApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with app.signed_in_client() as (client, _), event_stream(client) as events:
        assert (await next_event(events)).event == "ready"

        await run_out_the_sessions(app, monkeypatch)

        assert (await next_event(events)).event == "ready"
        assert (await next_event(events)).event == "session-expired"
        with pytest.raises(StopAsyncIteration):
            await next_event(events)


async def test_signing_out_ends_the_open_streams(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token), event_stream(client) as events:
        await next_event(events)

        await client.post("/logout", data={"csrf_token": token})

        with pytest.raises(StopAsyncIteration):
            await next_event(events)


async def test_the_listener_reconnects_and_catches_up(app: RunningApp, database: Database) -> None:
    async with app.signed_in_client() as (client, _), event_stream(client) as events:
        await next_event(events)

        await terminate_listener(database)

        async def disconnected() -> bool:
            return not app.context.listener.connected.is_set()

        await eventually(disconnected)
        await change(database, await app.create_account(), True)

        assert await next_event(events) == Received("state", "1")
        assert await next_event(events) == Received("refresh", "1")


async def test_a_resuming_client_never_receives_an_id_it_already_has(
    app: RunningApp, database: Database
) -> None:
    account_id = await app.create_account()
    for paused in (True, False, True):
        await change(database, account_id, paused)
    async with app.signed_in_client() as (client, _), event_stream(client, "3") as events:
        for event_id in (1, 2, 3, 4):
            app.context.broker.publish(account_id, LiveMessage(event="state", id=event_id))

        assert await next_event(events) == Received("state", "4")


async def test_open_streams_follow_ids_that_start_again(
    app: RunningApp, database: Database
) -> None:
    async with app.signed_in_client() as (client, _), event_stream(client) as events:
        await next_event(events)
        account_id = await app.create_account()
        for paused in (True, False, True):
            await change(database, account_id, paused)
        for event_id in ("1", "2", "3"):
            assert await next_event(events) == Received("state", event_id)

        async with database.unit_of_work() as session:
            await session.execute(text("TRUNCATE account_events RESTART IDENTITY"))
        await terminate_listener(database)

        assert await next_event(events) == Received("refresh", "0")
        await change(database, account_id, False)
        assert await next_event(events) == Received("state", "1")


async def test_a_subscriber_that_falls_behind_is_disconnected() -> None:
    broker = Broker(queue_size=2)
    account_id = uuid4()
    slow = broker.subscribe(account_session(account_id))

    for event_id in range(3):
        broker.publish(account_id, LiveMessage(event="state", id=event_id))

    assert broker.subscriber_count == 0
    with pytest.raises(asyncio.QueueShutDown):
        await slow.receive()


async def test_a_closed_broker_accepts_no_new_subscribers() -> None:
    broker = Broker(queue_size=2)
    broker.close()

    subscription = broker.subscribe(account_session(uuid4()))

    assert broker.subscriber_count == 0
    with pytest.raises(asyncio.QueueShutDown):
        await subscription.receive()
