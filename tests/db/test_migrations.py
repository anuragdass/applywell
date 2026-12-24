import asyncio
import os
import sys

from alembic import command
from alembic.config import Config
from sqlalchemy import text

from applywell.db.connection import Database
from tests.conftest import ROOT, add_account

# The last revision in which every account shared the agent state and the events.
SHARED_STATE_REVISION = "bd24539338ec"


async def test_models_and_migrations_agree(migrated: None) -> None:
    await asyncio.to_thread(command.check, Config(ROOT / "alembic.ini"))


async def test_migrations_can_be_undone_and_applied_again(database: Database) -> None:
    config = Config(ROOT / "alembic.ini")

    await asyncio.to_thread(command.downgrade, config, "base")
    await asyncio.to_thread(command.upgrade, config, "head")

    await asyncio.to_thread(command.check, config)


async def test_a_database_with_shared_rows_can_be_upgraded_and_downgraded(
    database: Database,
) -> None:
    config = Config(ROOT / "alembic.ini")
    await asyncio.to_thread(command.downgrade, config, SHARED_STATE_REVISION)
    try:
        async with database.unit_of_work() as session:
            await session.execute(text("INSERT INTO agent_state (id, paused) VALUES (1, true)"))
            await session.execute(
                text("INSERT INTO events (kind, payload) VALUES ('agent_state_changed', '{}')")
            )

        await asyncio.to_thread(command.upgrade, config, "head")
        await asyncio.to_thread(command.check, config)
        await add_account(database)
        await asyncio.to_thread(command.downgrade, config, SHARED_STATE_REVISION)
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")


async def test_a_migration_gives_up_on_a_locked_table(database: Database) -> None:
    async with database.unit_of_work() as session:
        await session.execute(text("LOCK TABLE alembic_version IN ACCESS EXCLUSIVE MODE"))
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "alembic",
            "upgrade",
            "head",
            cwd=ROOT,
            env=os.environ | {"DB_MIGRATION_LOCK_TIMEOUT_SECONDS": "1"},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            async with asyncio.timeout(10):
                output, _ = await process.communicate()
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()

    assert process.returncode != 0
    assert "lock timeout" in output.decode()
