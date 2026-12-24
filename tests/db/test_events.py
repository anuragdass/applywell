import asyncio
import logging
import random

import pytest

from applywell.db.agent_state import get_agent_state, set_paused
from applywell.db.connection import Database
from applywell.db.events import (
    can_resume_after,
    events_after,
    latest_event_id,
    prune_events,
    publish_event,
)
from applywell.schemas.events import AgentStateChanged

WRITERS = 25


async def write_event(database: Database, hold_seconds: float = 0) -> int:
    async with database.unit_of_work() as session:
        event_id = await publish_event(
            session, "agent_state_changed", AgentStateChanged(paused=True)
        )
        await asyncio.sleep(hold_seconds)
    return event_id


async def test_a_later_writer_cannot_commit_a_higher_id_first(database: Database) -> None:
    release = asyncio.Event()
    first_has_id = asyncio.Event()

    async def slow_writer() -> int:
        async with database.unit_of_work() as session:
            event_id = await publish_event(
                session, "agent_state_changed", AgentStateChanged(paused=True)
            )
            first_has_id.set()
            await release.wait()
        return event_id

    first = asyncio.create_task(slow_writer())
    await first_has_id.wait()
    second = asyncio.create_task(write_event(database))
    done, _ = await asyncio.wait({second}, timeout=0.5)
    assert not done

    release.set()

    assert await first < await second


async def test_a_resuming_reader_misses_nothing_under_concurrent_writers(
    database: Database,
) -> None:
    writers = asyncio.gather(
        *(write_event(database, random.uniform(0, 0.02)) for _ in range(WRITERS))  # noqa: S311
    )
    seen: list[int] = []

    while len(seen) < WRITERS:
        async with database.unit_of_work() as session:
            seen += [event.id for event in await events_after(session, max(seen, default=0))]
        await asyncio.sleep(0)

    assert seen == sorted(await writers)


async def test_pruning_keeps_the_newest_events(database: Database) -> None:
    ids = [await write_event(database) for _ in range(5)]

    for _ in range(2):
        async with database.unit_of_work() as session:
            await prune_events(session, keep=2)

    async with database.unit_of_work() as session:
        assert [event.id for event in await events_after(session, 0)] == ids[-2:]
        assert await can_resume_after(session, ids[2])
        assert not await can_resume_after(session, ids[1])
        assert not await can_resume_after(session, ids[-1] + 1)


async def test_pruning_does_not_read_the_removed_events_back(
    database: Database, caplog: pytest.LogCaptureFixture
) -> None:
    for _ in range(2):
        await write_event(database)
    caplog.set_level(logging.INFO, logger="sqlalchemy.engine")

    async with database.unit_of_work() as session:
        await prune_events(session, keep=1)

    [deletion] = [message for message in caplog.messages if message.startswith("DELETE")]
    assert "RETURNING" not in deletion


async def test_pruning_fewer_events_than_the_limit_removes_nothing(database: Database) -> None:
    await write_event(database)

    async with database.unit_of_work() as session:
        await prune_events(session, keep=10)
        assert await latest_event_id(session) == 1


async def test_an_empty_log_can_only_be_resumed_from_the_start(database: Database) -> None:
    async with database.unit_of_work() as session:
        assert await can_resume_after(session, 0)
        assert not await can_resume_after(session, 3)


async def test_first_reads_at_the_same_time_create_one_state_row(database: Database) -> None:
    async def read() -> bool:
        async with database.unit_of_work() as session:
            return (await get_agent_state(session)).paused

    assert await asyncio.gather(*(read() for _ in range(10))) == [False] * 10


async def test_pausing_twice_at_once_records_one_change(database: Database) -> None:
    async def pause() -> bool:
        async with database.unit_of_work() as session:
            return (await set_paused(session, True)).paused

    assert list(await asyncio.gather(pause(), pause())) == [True, True]
    async with database.unit_of_work() as session:
        events = await events_after(session, 0)
        assert [event.payload.paused for event in events] == [True]
