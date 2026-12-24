import asyncio
import contextlib
import logging
from collections.abc import Callable

import pytest
from sqlalchemy import text
from sqlalchemy.pool import QueuePool

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.web.context import WEB_APPLICATION_NAME
from tests.conftest import count_connections, eventually
from tests.tcp_link import TcpLink
from tests.web.conftest import RunningApp, running_app

STREAMS = 40


def checked_out(app: RunningApp) -> int:
    pool = app.context.database.engine.pool
    assert isinstance(pool, QueuePool)
    return pool.checkedout()


async def open_raw_request(
    app: RunningApp, path: str, cookie: str, accept: str = "*/*"
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_connection("127.0.0.1", app.port)
    headers = f"Host: 127.0.0.1\r\nAccept: {accept}\r\nCookie: applywell_session={cookie}"
    writer.write(f"GET {path} HTTP/1.1\r\n{headers}\r\n\r\n".encode())
    await writer.drain()
    return reader, writer


async def test_dropped_streams_and_requests_leave_nothing_behind(
    app: RunningApp, database: Database
) -> None:
    cookie = (await app.new_session()).token.get_secret_value()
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
        await session.execute(text("LOCK TABLE account_agent_states IN ACCESS EXCLUSIVE MODE"))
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
    cookie = (await app.new_session()).token.get_secret_value()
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


async def test_streams_dropped_while_held_for_an_outage_leave_nothing_behind(
    app_settings: Callable[..., Settings], settings: Settings, database: Database
) -> None:
    async with TcpLink(settings.postgres_host, settings.postgres_port) as link:
        proxied = app_settings(postgres_host="127.0.0.1", postgres_port=link.port)
        async with running_app(proxied) as app:
            link.cut()

            async def disconnected() -> bool:
                return not app.context.listener.connected.is_set()

            await eventually(disconnected)
            streams = [
                await open_raw_request(app, "/events", "unchecked", "text/event-stream")
                for _ in range(STREAMS)
            ]

            async def all_held() -> bool:
                return app.context.broker.subscriber_count == STREAMS

            await eventually(all_held)
            for _, writer in streams:
                writer.transport.abort()

            async def all_released() -> bool:
                return app.context.broker.subscriber_count == 0

            await eventually(all_released)
