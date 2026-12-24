import asyncio

import pytest
from pydantic import SecretStr
from sqlalchemy import delete, func, select

from applywell.db.connection import Database
from applywell.db.events import prune_events
from applywell.db.models import AccountRecord, AgentStateRecord, EventRecord
from applywell.schemas.accounts import LiveSession
from tests.web.conftest import RunningApp
from tests.web.sse import Received
from tests.web.test_live_updates import change, event_stream, next_event

OTHER_EMAIL = "other@example.com"
HTMX = {"HX-Request": "true"}


async def delete_account(database: Database, email: str) -> None:
    async with database.unit_of_work() as session:
        await session.execute(delete(AccountRecord).where(AccountRecord.email == email))


async def test_pausing_one_account_changes_nothing_for_the_other(app: RunningApp) -> None:
    async with (
        app.signed_in_client() as (client, token),
        app.signed_in_client(OTHER_EMAIL) as (other, other_token),
        event_stream(client) as events,
        event_stream(other) as other_events,
    ):
        await next_event(events)
        await next_event(other_events)

        await client.post("/agent/pause", data={"csrf_token": token}, headers=HTMX)
        other_page = (await other.get("/")).text
        other_status = (await other.get("/agent/status", headers=HTMX)).text
        await other.post("/agent/pause", data={"csrf_token": other_token}, headers=HTMX)
        await client.post("/agent/resume", data={"csrf_token": token}, headers=HTMX)

        assert await next_event(events) == Received("state", "1")
        assert await next_event(events) == Received("state", "3")
        assert await next_event(other_events) == Received("state", "2")
        assert "/agent/pause" in other_page
        assert "/agent/pause" in other_status
        assert "/agent/resume" in (await other.get("/")).text
        assert "/agent/pause" in (await client.get("/")).text


async def test_a_reconnecting_stream_is_sent_only_what_its_account_missed(
    app: RunningApp, database: Database
) -> None:
    mine = await app.create_account()
    theirs = await app.create_account(OTHER_EMAIL)
    for account_id, paused in ((mine, True), (theirs, True), (mine, False), (theirs, False)):
        await change(database, account_id, paused)

    async with app.signed_in_client(OTHER_EMAIL) as (other, _), event_stream(other, "2") as events:
        assert await next_event(events) == Received("state", "4")
        await change(database, mine, True)
        await change(database, theirs, True)
        assert await next_event(events) == Received("state", "6")


@pytest.mark.parametrize(
    "last_event_id",
    ["1", "3", "99", "0", "2"],
    ids=["another account's", "another account's newest", "invented", "nothing", "pruned"],
)
async def test_a_last_event_id_that_is_in_doubt_gets_a_refresh_and_nothing_else(
    app: RunningApp, database: Database, last_event_id: str
) -> None:
    mine = await app.create_account()
    theirs = await app.create_account(OTHER_EMAIL)
    for account_id, paused in ((mine, True), (theirs, True), (mine, False), (theirs, False)):
        await change(database, account_id, paused)
    async with database.unit_of_work() as session:
        await prune_events(session, keep=2)

    async with (
        app.signed_in_client(OTHER_EMAIL) as (other, _),
        event_stream(other, last_event_id) as events,
    ):
        assert await next_event(events) == Received("refresh", "4")
        await change(database, theirs, True)
        assert await next_event(events) == Received("state", "5")


async def test_an_account_without_events_is_never_sent_the_position_of_another(
    app: RunningApp, database: Database
) -> None:
    mine = await app.create_account()
    await change(database, mine, True)

    async with app.signed_in_client(OTHER_EMAIL) as (other, _):
        async with event_stream(other) as events:
            assert await next_event(events) == Received("ready", "0")
        async with event_stream(other, "1") as events:
            assert await next_event(events) == Received("refresh", "0")


async def test_signing_out_closes_only_the_streams_of_that_session(
    app: RunningApp, database: Database
) -> None:
    mine = await app.create_account()
    theirs = await app.create_account(OTHER_EMAIL)
    async with (
        app.signed_in_client() as (first, token),
        app.signed_in_client() as (second, _),
        app.signed_in_client(OTHER_EMAIL) as (other, _),
        event_stream(first) as first_events,
        event_stream(first) as first_tab,
        event_stream(second) as second_events,
        event_stream(other) as other_events,
    ):
        for events in (first_events, first_tab, second_events, other_events):
            await next_event(events)

        await change(database, mine, True)

        for events in (first_events, first_tab, second_events):
            assert await next_event(events) == Received("state", "1")

        await first.post("/logout", data={"csrf_token": token})

        for events in (first_events, first_tab):
            with pytest.raises(StopAsyncIteration):
                await next_event(events)
        await change(database, mine, False)
        await change(database, theirs, True)
        assert await next_event(second_events) == Received("state", "2")
        assert await next_event(other_events) == Received("state", "3")


async def test_deleting_an_account_with_an_open_stream_leaves_the_others_working(
    app: RunningApp, database: Database
) -> None:
    mine = await app.create_account()
    theirs = await app.create_account(OTHER_EMAIL)
    async with (
        app.signed_in_client() as (client, _),
        app.signed_in_client(OTHER_EMAIL) as (other, _),
        event_stream(client) as events,
        event_stream(other) as other_events,
    ):
        await next_event(events)
        await next_event(other_events)
        await change(database, mine, True)
        await change(database, theirs, True)
        await next_event(events)
        await next_event(other_events)

        await delete_account(database, "person@example.com")
        await change(database, theirs, False)

        assert await next_event(other_events) == Received("state", "3")
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.5):
                await anext(events)
        refused = await client.get("/agent/status", headers=HTMX)

    assert refused.status_code == 401
    assert refused.headers["HX-Redirect"] == "/login?expired=1"
    async with database.unit_of_work() as session:
        for record in (AgentStateRecord, EventRecord):
            owners = select(func.array_agg(record.account_id.distinct()))
            assert await session.scalar(owners) == [theirs]


@pytest.mark.parametrize("htmx", [False, True])
@pytest.mark.parametrize("path", ["/agent/pause", "/"])
async def test_an_account_deleted_during_a_request_is_asked_to_sign_in(
    app: RunningApp, database: Database, monkeypatch: pytest.MonkeyPatch, path: str, htmx: bool
) -> None:
    find_session = app.context.accounts.find_session

    async def find_then_delete(token: SecretStr) -> LiveSession | None:
        found = await find_session(token)
        await delete_account(database, "person@example.com")
        return found

    async with app.signed_in_client() as (client, token):
        monkeypatch.setattr(app.context.accounts, "find_session", find_then_delete)
        async with database.unit_of_work() as session:
            await session.execute(delete(AgentStateRecord))
        headers = HTMX if htmx else {}
        if path == "/":
            response = await client.get(path, headers=headers)
        else:
            response = await client.post(path, data={"csrf_token": token}, headers=headers)

    if htmx:
        assert (response.status_code, response.headers["HX-Redirect"]) == (401, "/login?expired=1")
    else:
        assert (response.status_code, response.headers["location"]) == (303, "/login?expired=1")
