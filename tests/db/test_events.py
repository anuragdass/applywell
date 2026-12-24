import asyncio
import logging
import random
from uuid import UUID

import pytest

from applywell.db.agent_state import get_agent_state, set_paused
from applywell.db.connection import Database
from applywell.db.events import (
    events_of_all_accounts_after,
    events_resuming_after,
    latest_event_id,
    prune_events,
    publish_event,
)
from applywell.schemas.events import AgentStateChanged

WRITERS = 25


async def write_event(database: Database, account_id: UUID, hold_seconds: float = 0) -> int:
    async with database.unit_of_work() as session:
        event_id = await publish_event(
            session, account_id, "agent_state_changed", AgentStateChanged(paused=True)
        )
        await asyncio.sleep(hold_seconds)
    return event_id


async def test_a_later_writer_cannot_commit_a_higher_id_first(
    database: Database, account_id: UUID
) -> None:
    release = asyncio.Event()
    first_has_id = asyncio.Event()

    async def slow_writer() -> int:
        async with database.unit_of_work() as session:
            event_id = await publish_event(
                session, account_id, "agent_state_changed", AgentStateChanged(paused=True)
            )
            first_has_id.set()
            await release.wait()
        return event_id

    first = asyncio.create_task(slow_writer())
    await first_has_id.wait()
    second = asyncio.create_task(write_event(database, account_id))
    done, _ = await asyncio.wait({second}, timeout=0.5)
    assert not done

    release.set()

    assert await first < await second


async def test_a_resuming_reader_misses_nothing_under_concurrent_writers(
    database: Database, account_id: UUID
) -> None:
    writers = asyncio.gather(
        *(write_event(database, account_id, random.uniform(0, 0.02)) for _ in range(WRITERS))  # noqa: S311
    )
    seen: list[int] = []

    while len(seen) < WRITERS:
        async with database.unit_of_work() as session:
            seen += [
                event.id
                for event in await events_of_all_accounts_after(session, max(seen, default=0))
            ]
        await asyncio.sleep(0)

    assert seen == sorted(await writers)


async def test_pruning_keeps_the_newest_events(database: Database, account_id: UUID) -> None:
    ids = [await write_event(database, account_id) for _ in range(5)]

    for _ in range(2):
        async with database.unit_of_work() as session:
            await prune_events(session, keep=2)

    async with database.unit_of_work() as session:
        assert [event.id for event in await events_of_all_accounts_after(session, 0)] == ids[-2:]
        resumed = await events_resuming_after(session, account_id, ids[-2])
        assert resumed is not None
        assert [event.id for event in resumed] == ids[-1:]
        assert await events_resuming_after(session, account_id, ids[-1]) == []
        for unusable in (ids[2], ids[-1] + 1):
            assert await events_resuming_after(session, account_id, unusable) is None


async def test_pruning_does_not_read_the_removed_events_back(
    database: Database, account_id: UUID, caplog: pytest.LogCaptureFixture
) -> None:
    for _ in range(2):
        await write_event(database, account_id)
    caplog.set_level(logging.INFO, logger="sqlalchemy.engine")

    async with database.unit_of_work() as session:
        await prune_events(session, keep=1)

    [deletion] = [message for message in caplog.messages if message.startswith("DELETE")]
    assert "RETURNING" not in deletion


async def test_pruning_fewer_events_than_the_limit_removes_nothing(
    database: Database, account_id: UUID
) -> None:
    await write_event(database, account_id)

    async with database.unit_of_work() as session:
        await prune_events(session, keep=10)
        assert await latest_event_id(session, account_id) == 1


async def test_an_empty_log_cannot_be_resumed(database: Database, account_id: UUID) -> None:
    async with database.unit_of_work() as session:
        for position in (0, 3):
            assert await events_resuming_after(session, account_id, position) is None


async def test_first_reads_at_the_same_time_create_one_state_row(
    database: Database, account_id: UUID
) -> None:
    async def read() -> bool:
        async with database.unit_of_work() as session:
            return (await get_agent_state(session, account_id)).paused

    assert await asyncio.gather(*(read() for _ in range(10))) == [False] * 10


async def test_pausing_twice_at_once_records_one_change(
    database: Database, account_id: UUID
) -> None:
    async def pause() -> bool:
        async with database.unit_of_work() as session:
            return (await set_paused(session, account_id, True)).paused

    assert list(await asyncio.gather(pause(), pause())) == [True, True]
    async with database.unit_of_work() as session:
        events = await events_of_all_accounts_after(session, 0)
        assert [event.payload.paused for event in events] == [True]
