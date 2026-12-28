import asyncio
import os
from collections.abc import AsyncGenerator, Awaitable, Callable
from datetime import datetime
from pathlib import Path
from socket import gethostbyname
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from langchain_core.messages import AIMessage
from playwright.async_api import Browser, async_playwright
from pydantic import SecretStr
from sqlalchemy import delete, func, select, text, update

from applywell.clients import chat_model
from applywell.clients.chat_model import AnswerDefaults, CandidateModel
from applywell.config import Settings
from applywell.db.accounts import create_account
from applywell.db.connection import Database
from applywell.db.models import AccountRecord, AccountSessionRecord
from applywell.schemas.accounts import NewAccount
from applywell.schemas.llm import ModelChoice, Provider
from applywell.services import rate_limit
from tests.parallel import (
    keep_browser_tests_together,
    refuse_more_workers_than_redis_databases,
    use_databases_of_its_own,
)
from tests.practice_form import OFFLINE
from tests.services.resume_facts.fake_model import FakeModel, UseModel

ROOT = Path(__file__).parent.parent
TEST_APPLICATION_NAME = "applywell-tests"
UNUSABLE_HASH = SecretStr("not-a-password-hash")
REQUIRED_VARIABLES = {
    "DEBUG": "true",
    "POSTGRES_USER": "applywell",
    "POSTGRES_PASSWORD": "a-real-database-password",
    "POSTGRES_DB": "applywell",
    "REDIS_PASSWORD": "a-real-redis-password",
    "SECRET_KEY": "a-real-secret-key-of-sufficient-length",
}


def pytest_configure(config: pytest.Config) -> None:
    if worker := os.environ.get("PYTEST_XDIST_WORKER"):
        use_databases_of_its_own(worker)
    elif workers := config.getoption("numprocesses", default=None):
        refuse_more_workers_than_redis_databases(workers)


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    keep_browser_tests_together(items)


@pytest.fixture(autouse=True)
def attempt_counts_of_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rate_limit, "KEY_PREFIX", f"{rate_limit.KEY_PREFIX}{uuid4().hex}:")


async def eventually(condition: Callable[[], Awaitable[bool]], timeout_seconds: float = 20) -> None:
    async with asyncio.timeout(timeout_seconds):
        while True:
            if await condition():
                return
            await asyncio.sleep(0.05)


async def database_time(database: Database) -> datetime:
    async with database.unit_of_work() as session:
        moment = await session.scalar(select(func.clock_timestamp()))
    assert isinstance(moment, datetime)
    return moment


async def count_connections(database: Database, application_name: str) -> int:
    async with database.unit_of_work() as session:
        count = await session.scalar(
            text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND application_name = :name"
            ),
            {"name": application_name},
        )
    return int(count or 0)


async def add_account(
    database: Database,
    email: str = "person@example.com",
    password_hash: SecretStr | None = None,
) -> UUID:
    async with database.unit_of_work() as session:
        new_account = NewAccount(email=email, password_hash=password_hash or UNUSABLE_HASH)
        return (await create_account(session, new_account)).id


async def delete_account(database: Database, account_id: UUID) -> None:
    async with database.unit_of_work() as session:
        await session.execute(delete(AccountRecord).where(AccountRecord.id == account_id))


async def expire_sessions(database: Database) -> None:
    async with database.unit_of_work() as session:
        await session.execute(update(AccountSessionRecord).values(expires_at=func.now()))


async def count_blocked_on_a_lock(database: Database) -> int:
    async with database.unit_of_work() as session:
        count = await session.scalar(
            text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() "
                "AND application_name = :name AND wait_event_type = 'Lock'"
            ),
            {"name": TEST_APPLICATION_NAME},
        )
    return int(count or 0)


async def is_blocked_on_a_lock(database: Database) -> bool:
    return await count_blocked_on_a_lock(database) > 0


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
            text(
                "TRUNCATE account_agent_states, account_events, accounts, job_boards, "
                "posting_readings, contact_lookups RESTART IDENTITY CASCADE"
            )
        )
    yield database
    await database.dispose()


@pytest.fixture
async def account_id(database: Database) -> UUID:
    return await add_account(database)


@pytest.fixture(scope="module")
async def offline_browser() -> AsyncGenerator[Browser]:
    async with async_playwright() as playwright:
        # The browser-tests containers run the same tests in Lightpanda.
        remote = os.environ.get("PRACTICE_BROWSER")
        browser = await (
            playwright.chromium.connect_over_cdp(f"ws://{gethostbyname(remote)}:9223")
            if remote
            else playwright.chromium.launch(args=OFFLINE)
        )
        yield browser
        await browser.close()


@pytest.fixture
def use_model(monkeypatch: pytest.MonkeyPatch) -> UseModel:
    def use(
        *replies: AIMessage,
        failure: Exception | None = None,
        meanwhile: Callable[[], Awaitable[object]] | None = None,
    ) -> FakeModel:
        model = FakeModel(messages=iter(replies), failure=failure, meanwhile=meanwhile)

        def build(
            settings: Settings, choice: ModelChoice, defaults: AnswerDefaults
        ) -> CandidateModel:
            return CandidateModel(model, Provider.GROQ)

        monkeypatch.setattr(chat_model, "build_chat_model", build)
        return model

    return use
