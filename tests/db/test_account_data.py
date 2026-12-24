import asyncio
from uuid import UUID, uuid4

import pytest
from sqlalchemy import ScalarResult, Select, delete, select

from applywell.db.accounts import AccountNotFoundError, lock_account
from applywell.db.agent_state import get_agent_state, set_paused
from applywell.db.connection import Database
from applywell.db.events import (
    events_of_all_accounts_after,
    events_resuming_after,
    latest_event_id,
    latest_event_id_of_all_accounts,
    prune_events,
    publish_event,
)
from applywell.db.models import AccountRecord, AgentStateRecord, EventRecord
from applywell.schemas.events import AgentStateChanged
from tests.conftest import add_account, eventually, is_blocked_on_a_lock


@pytest.fixture
async def other_id(database: Database) -> UUID:
    return await add_account(database, "other@example.com")


async def pause(database: Database, account_id: UUID, paused: bool = True) -> None:
    async with database.unit_of_work() as session:
        await set_paused(session, account_id, paused)


async def publish(database: Database, account_id: UUID) -> int:
    async with database.unit_of_work() as session:
        return await publish_event(
            session, account_id, "agent_state_changed", AgentStateChanged(paused=True)
        )


async def delete_account(database: Database, account_id: UUID) -> None:
    async with database.unit_of_work() as session:
        await session.execute(delete(AccountRecord).where(AccountRecord.id == account_id))


async def prune(database: Database, keep: int) -> None:
    async with database.unit_of_work() as session:
        await prune_events(session, keep)


async def owners(database: Database) -> tuple[set[UUID], set[UUID]]:
    async with database.unit_of_work() as session:
        states = await session.scalars(select(AgentStateRecord.account_id))
        events = await session.scalars(select(EventRecord.account_id))
        return set(states), set(events)


async def test_pausing_one_account_leaves_the_other_as_it_was(
    database: Database, account_id: UUID, other_id: UUID
) -> None:
    await pause(database, account_id)

    async with database.unit_of_work() as session:
        assert (await get_agent_state(session, account_id)).paused
        assert not (await get_agent_state(session, other_id)).paused
        assert await latest_event_id(session, other_id) == 0


async def test_each_account_reads_only_its_own_events(
    database: Database, account_id: UUID, other_id: UUID
) -> None:
    mine = [await publish(database, account_id)]
    theirs = [await publish(database, other_id)]
    mine.append(await publish(database, account_id))
    theirs.append(await publish(database, other_id))

    async with database.unit_of_work() as session:
        for owner, ids in ((account_id, mine), (other_id, theirs)):
            resumed = await events_resuming_after(session, owner, ids[0])
            assert resumed is not None
            assert [event.id for event in resumed] == ids[1:]
        assert await latest_event_id(session, account_id) == mine[-1]
        assert await latest_event_id(session, other_id) == theirs[-1]
        assert await latest_event_id_of_all_accounts(session) == theirs[-1]
        routed = await events_of_all_accounts_after(session, 0)

    assert [(event.id, event.account_id) for event in routed] == sorted(
        [(event_id, account_id) for event_id in mine]
        + [(event_id, other_id) for event_id in theirs]
    )


async def test_only_an_id_of_the_account_itself_can_be_resumed_from(
    database: Database, account_id: UUID, other_id: UUID
) -> None:
    mine = await publish(database, account_id)
    theirs = await publish(database, other_id)

    async with database.unit_of_work() as session:
        assert await events_resuming_after(session, account_id, mine) == []
        for unusable in (0, theirs, theirs + 1):
            assert await events_resuming_after(session, account_id, unusable) is None


async def test_a_busy_account_pushes_out_a_quiet_one_which_then_cannot_resume(
    database: Database, account_id: UUID, other_id: UUID
) -> None:
    quiet = await publish(database, account_id)
    busy = [await publish(database, other_id) for _ in range(3)]

    await prune(database, keep=2)

    async with database.unit_of_work() as session:
        assert await events_resuming_after(session, account_id, quiet) is None
        assert await latest_event_id(session, account_id) == 0
        assert await events_resuming_after(session, other_id, busy[-2]) is not None


async def test_a_cleanup_during_a_resume_cannot_make_it_skip_events(
    database: Database, account_id: UUID, other_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = await publish(database, account_id)
    missed = await publish(database, account_id)
    await publish(database, other_id)

    async with database.unit_of_work() as session:
        read = session.scalars

        async def read_then_clean_up(query: Select[EventRecord]) -> ScalarResult[EventRecord]:
            result = await read(query)
            await prune(database, keep=1)
            return result

        monkeypatch.setattr(session, "scalars", read_then_clean_up)
        resumed = await events_resuming_after(session, account_id, seen)

    assert resumed is not None
    assert [event.id for event in resumed] == [missed]


async def test_an_account_with_no_state_yet_gets_one_however_many_ask_at_once(
    database: Database, account_id: UUID, other_id: UUID
) -> None:
    async def read(owner: UUID) -> bool:
        async with database.unit_of_work() as session:
            return (await get_agent_state(session, owner)).paused

    reads = [read(owner) for owner in (account_id, other_id) * 5]

    assert await asyncio.gather(*reads) == [False] * 10
    assert (await owners(database))[0] == {account_id, other_id}


async def test_deleting_an_account_removes_only_what_belongs_to_it(
    database: Database, account_id: UUID, other_id: UUID
) -> None:
    await pause(database, account_id)
    await pause(database, other_id)

    await delete_account(database, account_id)

    assert await owners(database) == ({other_id}, {other_id})


async def test_nothing_is_saved_for_an_account_that_does_not_exist(database: Database) -> None:
    gone = uuid4()

    for attempt in (pause(database, gone), publish(database, gone)):
        with pytest.raises(AccountNotFoundError):
            await attempt
    async with database.unit_of_work() as session:
        with pytest.raises(AccountNotFoundError):
            await get_agent_state(session, gone)

    assert await owners(database) == (set(), set())


async def test_a_deletion_that_starts_first_does_not_deadlock_a_pause(
    database: Database, account_id: UUID
) -> None:
    await pause(database, account_id, paused=False)

    async with database.unit_of_work() as session:
        await session.execute(
            select(AccountRecord.id).where(AccountRecord.id == account_id).with_for_update()
        )
        pausing = asyncio.create_task(pause(database, account_id))
        await eventually(lambda: is_blocked_on_a_lock(database))
        await session.execute(delete(AccountRecord).where(AccountRecord.id == account_id))

    with pytest.raises(AccountNotFoundError):
        await pausing
    assert await owners(database) == (set(), set())


async def test_a_deletion_waits_for_a_pause_that_is_being_saved(
    database: Database, account_id: UUID
) -> None:
    async with database.unit_of_work() as session:
        await set_paused(session, account_id, True)
        deleting = asyncio.create_task(delete_account(database, account_id))
        await eventually(lambda: is_blocked_on_a_lock(database))
    await deleting

    assert await owners(database) == (set(), set())


async def test_an_account_being_deleted_does_not_hold_up_other_writers(
    database: Database, account_id: UUID, other_id: UUID
) -> None:
    async with database.unit_of_work() as session:
        await session.execute(delete(AccountRecord).where(AccountRecord.id == account_id))
        publishing = asyncio.create_task(publish(database, account_id))
        await eventually(lambda: is_blocked_on_a_lock(database))
        async with asyncio.timeout(5):
            await publish(database, other_id)

    with pytest.raises(AccountNotFoundError):
        await publishing


async def test_locking_an_account_says_whether_it_exists(
    database: Database, account_id: UUID
) -> None:
    async with database.unit_of_work() as session:
        assert await lock_account(session, account_id)
        assert not await lock_account(session, uuid4())


async def test_cleanup_does_not_deadlock_a_deletion_that_is_under_way(
    database: Database, account_id: UUID, other_id: UUID
) -> None:
    first = await publish(database, account_id)
    await publish(database, account_id)
    newest = await publish(database, other_id)

    async with database.unit_of_work() as session:
        # A cascade holds some of the account's events while it reaches for the others.
        await session.execute(
            delete(EventRecord).where(EventRecord.account_id == account_id, EventRecord.id > first)
        )
        cleaning = asyncio.create_task(prune(database, keep=1))
        await eventually(lambda: is_blocked_on_a_lock(database))
        await session.execute(delete(AccountRecord).where(AccountRecord.id == account_id))
    await cleaning

    async with database.unit_of_work() as session:
        assert [event.id for event in await events_of_all_accounts_after(session, 0)] == [newest]
