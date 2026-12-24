import asyncio
import logging
import os
import sys
from pathlib import Path

import httpx2
import pytest
from sqlalchemy import text

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.events import EVENTS_CHANNEL
from applywell.web import CONTAINER_PORT
from applywell.web.context import LISTENER_APPLICATION_NAME, WEB_APPLICATION_NAME
from tests.conftest import add_account, count_connections, eventually
from tests.web.conftest import RunningApp


async def announce_an_event_of_an_unknown_kind(database: Database) -> None:
    account_id = await add_account(database)
    async with database.unit_of_work() as session:
        await session.execute(
            text(
                "INSERT INTO account_events (account_id, kind, payload) "
                "VALUES (:account_id, 'unknown_kind', '{}')"
            ),
            {"account_id": account_id},
        )
        await session.execute(text("SELECT pg_notify(:channel, '')"), {"channel": EVENTS_CHANNEL})


async def web_connections(database: Database) -> int:
    return await count_connections(database, WEB_APPLICATION_NAME) + await count_connections(
        database, LISTENER_APPLICATION_NAME
    )


async def test_an_unexpected_listener_error_is_logged_and_stops_the_server(
    app: RunningApp, database: Database, caplog: pytest.LogCaptureFixture
) -> None:
    async with app.client() as client:
        assert (await client.get("/healthz")).status_code == 200

    await announce_an_event_of_an_unknown_kind(database)

    async with asyncio.timeout(10):
        await asyncio.shield(app.serving)
    assert app.server.listener_failed
    [record] = [entry for entry in caplog.records if entry.levelno == logging.CRITICAL]
    assert record.exc_info
    assert record.exc_info[0] is not None
    assert record.exc_info[0].__name__ == "ValidationError"

    async def all_closed() -> bool:
        return await web_connections(database) == 0

    await eventually(all_closed, 5)


async def test_the_process_exits_with_an_error_so_that_it_is_restarted(
    database: Database, settings: Settings, tmp_path: Path
) -> None:
    log = tmp_path / "web.log"
    with log.open("wb") as output:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "applywell.web",
            env=os.environ,
            stdout=output,
            stderr=output,
        )
    try:

        async def listening() -> bool:
            return await count_connections(database, LISTENER_APPLICATION_NAME) == 1

        await eventually(listening)
        async with httpx2.AsyncClient(base_url=f"http://127.0.0.1:{CONTAINER_PORT}") as client:

            async def serving() -> bool:
                try:
                    response = await client.get("/healthz", headers={"Host": "localhost"})
                except httpx2.ConnectError:
                    return False
                return response.status_code == 200

            await eventually(serving)

        await announce_an_event_of_an_unknown_kind(database)

        async with asyncio.timeout(20):
            assert await process.wait() == 1
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()

    written = log.read_text()
    assert "CRITICAL" in written
    assert "ValidationError" in written
    assert "Application shutdown complete" in written
    assert settings.postgres_password.get_secret_value() not in written
