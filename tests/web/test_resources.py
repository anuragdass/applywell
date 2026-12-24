import asyncio
import contextlib
import logging

import pytest
from sqlalchemy import text
from sqlalchemy.pool import QueuePool

from job_agent.db.connection import Database
from job_agent.web.context import WEB_APPLICATION_NAME
from tests.conftest import count_connections, eventually
from tests.web.conftest import RunningApp

STREAMS = 40


def checked_out(app: RunningApp) -> int:
    pool = app.context.database.engine.pool
    assert isinstance(pool, QueuePool)
    return pool.checkedout()


async def open_raw_request(
    app: RunningApp, path: str, cookie: str
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_connection("127.0.0.1", app.port)
    headers = f"Host: 127.0.0.1\r\nCookie: job_agent_session={cookie}"
    writer.write(f"GET {path} HTTP/1.1\r\n{headers}\r\n\r\n".encode())
    await writer.drain()
    return reader, writer


async def test_dropped_streams_and_requests_leave_nothing_behind(
    app: RunningApp, database: Database
) -> None:
    cookie = app.context.signer.issue()[0]
    async with app.signed_in_client() as (client, _):
        await client.get("/")
    baseline = await count_connections(database, WEB_APPLICATION_NAME)

    streams = [await open_raw_request(app, "/events", cookie) for _ in range(STREAMS)]

    async def all_subscribed() -> bool:
        return app.context.broker.subscriber_count == STREAMS and checked_out(app) == 0

    await eventually(all_subscribed)
    for _, writer in streams:
        writer.transport.abort()

    async with database.unit_of_work() as session:
        await session.execute(text("LOCK TABLE agent_state IN ACCESS EXCLUSIVE MODE"))
        requests = [
            await open_raw_request(app, path, cookie) for path in ["/", "/agent/status"] * 10
        ]
        await asyncio.sleep(0.5)
        for _, writer in requests:
            writer.transport.abort()

    async def settled() -> bool:
        return (
            app.context.broker.subscriber_count == 0
            and checked_out(app) == 0
            and await count_connections(database, WEB_APPLICATION_NAME)
            <= max(baseline, app.settings.db_pool_size)
        )

    await eventually(settled)


async def test_shutdown_with_open_streams_is_quick_and_quiet(
    app: RunningApp, caplog: pytest.LogCaptureFixture
) -> None:
    cookie = app.context.signer.issue()[0]
    streams = [await open_raw_request(app, "/events", cookie) for _ in range(5)]
    for reader, _ in streams:
        await reader.readuntil(b"event: ready")

    async with asyncio.timeout(5):
        await app.stop()

    for reader, writer in streams:
        with contextlib.suppress(ConnectionError):
            await reader.read()
        writer.close()
    assert [record for record in caplog.records if record.levelno >= logging.ERROR] == []
