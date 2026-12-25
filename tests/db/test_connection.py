import asyncio
import contextlib
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from uuid import UUID

import pytest
from sqlalchemy import exc, text
from sqlalchemy.pool import QueuePool

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.events import events_of_all_accounts_after, publish_event
from applywell.schemas.events import AgentStateChanged
from tests.conftest import count_connections, eventually

PROBE_APPLICATION_NAME = "applywell-connection-tests"

type OpenDatabase = Callable[..., contextlib.AbstractAsyncContextManager[Database]]


@pytest.fixture
def open_database(settings: Settings) -> OpenDatabase:
    @asynccontextmanager
    async def opened(
        pool_size: int = 1, max_overflow: int = 0, **overrides: object
    ) -> AsyncGenerator[Database]:
        database = Database(
            settings.model_copy(update=overrides),
            PROBE_APPLICATION_NAME,
            pool_size,
            max_overflow,
        )
        try:
            yield database
        finally:
            await database.dispose()

    return opened


def checked_out(database: Database) -> int:
    pool = database.engine.pool
    assert isinstance(pool, QueuePool)
    return pool.checkedout()


async def busy_backends(database: Database) -> int:
    async with database.unit_of_work() as session:
        count = await session.scalar(
            text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() "
                "AND application_name = :name AND state <> 'idle'"
            ),
            {"name": PROBE_APPLICATION_NAME},
        )
    return int(count or 0)


async def backend_id(database: Database) -> int:
    async with database.unit_of_work() as session:
        return int(await session.scalar(text("SELECT pg_backend_pid()")) or 0)


async def write_event_then(
    database: Database, account_id: UUID, step: Callable[[], object]
) -> None:
    async with database.unit_of_work() as session:
        await publish_event(
            session, account_id, "agent_state_changed", AgentStateChanged(paused=True)
        )
        step()
        await session.execute(text("SELECT pg_sleep(30)"))


async def recorded_events(database: Database) -> int:
    async with database.unit_of_work() as session:
        return len(await events_of_all_accounts_after(session, 0))


async def test_an_error_rolls_back_the_unit_of_work(database: Database, account_id: UUID) -> None:
    def fail() -> None:
        raise LookupError

    with pytest.raises(LookupError):
        await write_event_then(database, account_id, fail)

    assert await recorded_events(database) == 0


async def test_cancellation_rolls_back_the_unit_of_work(
    database: Database, account_id: UUID
) -> None:
    written = asyncio.Event()
    writing = asyncio.create_task(write_event_then(database, account_id, written.set))
    await written.wait()
    await asyncio.sleep(0.2)

    writing.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await writing

    assert await recorded_events(database) == 0


async def test_cancelled_units_of_work_release_their_connections(
    database: Database, open_database: OpenDatabase
) -> None:
    async with open_database(pool_size=2, max_overflow=6) as probe:

        async def slow_query() -> None:
            async with probe.unit_of_work() as session:
                await session.execute(text("SELECT pg_sleep(30)"))

        async def all_running() -> bool:
            return await busy_backends(database) == 8

        tasks = [asyncio.create_task(slow_query()) for _ in range(8)]
        await eventually(all_running)
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task

        async def released() -> bool:
            return (
                checked_out(probe) == 0
                and await busy_backends(database) == 0
                and await count_connections(database, PROBE_APPLICATION_NAME) <= 2
            )

        await eventually(released, 10)


async def test_a_statement_that_runs_too_long_is_stopped(open_database: OpenDatabase) -> None:
    async with open_database(db_statement_timeout_seconds=0.5) as database:
        with pytest.raises(exc.OperationalError, match="statement timeout"):
            async with asyncio.timeout(10), database.unit_of_work() as session:
                await session.execute(text("SELECT pg_sleep(5)"))


async def test_a_transaction_left_idle_is_ended(open_database: OpenDatabase) -> None:
    async def linger(database: Database) -> None:
        async with database.unit_of_work() as session:
            await session.execute(text("SELECT 1"))
            await asyncio.sleep(1.5)
            await session.execute(text("SELECT 1"))

    async with open_database(db_statement_timeout_seconds=0.5) as database:
        with pytest.raises(exc.DBAPIError, match="idle-in-transaction timeout"):
            await linger(database)


async def test_waiting_for_a_free_connection_gives_up(open_database: OpenDatabase) -> None:
    async with (
        open_database(db_pool_timeout_seconds=0.5) as database,
        database.unit_of_work() as holder,
    ):
        await holder.execute(text("SELECT 1"))
        with pytest.raises(exc.TimeoutError):
            async with asyncio.timeout(5):
                await database.ping()


async def test_connecting_to_a_silent_server_gives_up(open_database: OpenDatabase) -> None:
    async def stay_silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read()
        writer.close()

    server = await asyncio.start_server(stay_silent, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with (
        server,
        open_database(
            postgres_host="127.0.0.1", postgres_port=port, db_connect_timeout_seconds=2
        ) as database,
    ):
        with pytest.raises(exc.OperationalError, match="timeout"):
            async with asyncio.timeout(8):
                await database.ping()


async def test_a_connection_lost_while_pooled_is_replaced(
    database: Database, open_database: OpenDatabase
) -> None:
    async with open_database() as probe:
        lost = await backend_id(probe)
        async with database.unit_of_work() as session:
            await session.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": lost})

        assert await backend_id(probe) != lost
