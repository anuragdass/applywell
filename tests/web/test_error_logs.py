import asyncio
import os
import socket
import sys
from pathlib import Path

import httpx2
from sqlalchemy import text

from applywell.db.connection import Database
from tests.conftest import eventually
from tests.web.conftest import csrf_token, submit_access_form

PRIVATE_NAME = "Meera Secretsmith"
SERVE = (
    "import socket, sys\n"
    "from applywell.startup import settings_or_exit\n"
    "from applywell.web.server import LiveAwareServer\n"
    "listener = socket.socket(fileno=int(sys.argv[1]))\n"
    "LiveAwareServer(settings_or_exit(), host='127.0.0.1', port=0).run([listener])\n"
)


async def save_the_basics(url: str, database: Database) -> int:
    async with httpx2.AsyncClient(base_url=url, headers={"Origin": url}, timeout=10) as client:

        async def answering() -> bool:
            try:
                return (await client.get("/healthz")).status_code == 200
            except httpx2.ConnectError:
                return False

        await eventually(answering)
        token = csrf_token((await client.get("/signup")).text)
        assert (await submit_access_form(client, token, "/signup")).status_code == 303
        token = csrf_token((await client.get("/setup/basics")).text)
        async with database.unit_of_work() as session:
            await session.execute(
                text(
                    "ALTER TABLE profile_facts ADD CONSTRAINT ck_refuses_this_name "
                    "CHECK (value->>'name' <> 'Meera Secretsmith')"
                )
            )
        try:
            response = await client.post(
                "/setup/basics",
                data={
                    "full_name": PRIVATE_NAME,
                    "city": "Nashik",
                    "country": "IN",
                    "phone_code": "IN",
                    "phone": "9876543210",
                    "markets": "india",
                    "csrf_token": token,
                },
            )
        finally:
            async with database.unit_of_work() as session:
                await session.execute(
                    text("ALTER TABLE profile_facts DROP CONSTRAINT ck_refuses_this_name")
                )
    return response.status_code


async def test_a_page_the_database_refuses_logs_the_constraint_and_not_the_row(
    database: Database, tmp_path: Path
) -> None:
    log = tmp_path / "web.log"
    with socket.socket() as listener, log.open("wb") as output:
        listener.bind(("127.0.0.1", 0))
        port: int = listener.getsockname()[1]
        handed_over = listener.fileno()
        process = await asyncio.create_subprocess_exec(
            *(sys.executable, "-c", SERVE, str(handed_over)),
            env=os.environ,
            stdout=output,
            stderr=output,
            pass_fds=(handed_over,),
        )
    try:
        status = await save_the_basics(f"http://127.0.0.1:{port}", database)
    finally:
        process.terminate()
        async with asyncio.timeout(20):
            await process.wait()

    written = log.read_text()
    assert status == 500
    assert "IntegrityError" in written
    assert "ck_refuses_this_name" in written
    assert "secretsmith" not in written.lower()
