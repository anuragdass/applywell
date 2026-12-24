import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from applywell.config import Settings
from applywell.db.connection import Database

ROOT = Path(__file__).parent.parent
TEST_APPLICATION_NAME = "applywell-tests"
REQUIRED_VARIABLES = {
    "DEBUG": "true",
    "POSTGRES_USER": "applywell",
    "POSTGRES_PASSWORD": "a-real-database-password",
    "POSTGRES_DB": "applywell",
    "REDIS_PASSWORD": "a-real-redis-password",
    "APP_PASSWORD": "a-real-app-password",
    "SECRET_KEY": "a-real-secret-key-of-sufficient-length",
}


async def eventually(condition: Callable[[], Awaitable[bool]], timeout_seconds: float = 20) -> None:
    async with asyncio.timeout(timeout_seconds):
        while True:
            if await condition():
                return
            await asyncio.sleep(0.05)


async def count_connections(database: Database, application_name: str) -> int:
    async with database.unit_of_work() as session:
        count = await session.scalar(
            text("SELECT count(*) FROM pg_stat_activity WHERE application_name = :name"),
            {"name": application_name},
        )
    return int(count or 0)


@pytest.fixture
def required_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    for name, value in REQUIRED_VARIABLES.items():
        monkeypatch.setenv(name, value)


@pytest.fixture(scope="session")
def settings() -> Settings:
    return Settings()


@pytest.fixture(scope="session")
async def migrated(settings: Settings) -> None:
    await asyncio.to_thread(command.upgrade, Config(ROOT / "alembic.ini"), "head")


@pytest.fixture
async def database(settings: Settings, migrated: None) -> AsyncGenerator[Database]:
    database = Database(settings, TEST_APPLICATION_NAME, pool_size=10, max_overflow=20)
    async with database.unit_of_work() as session:
        await session.execute(
            text("TRUNCATE agent_state, events, accounts, job_boards RESTART IDENTITY CASCADE")
        )
    yield database
    await database.dispose()
