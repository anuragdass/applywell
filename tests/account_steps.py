import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from uuid import UUID

import pytest
from argon2 import PasswordHasher
from pydantic import SecretBytes, SecretStr
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.account_sessions import create_session
from applywell.db.connection import Database
from applywell.db.models import AccountSessionRecord, PasswordCredentialRecord
from applywell.schemas.accounts import AccountSession, Credentials
from applywell.services import accounts
from applywell.services.passwords import verify_password
from tests.hashing import watch_hashing

EMAIL = "person@example.com"
PASSWORD = "plum caf\u00e9 orbit seventeen"
OTHER_PASSWORD = "a completely different phrase"
LIFETIME = timedelta(hours=1)


def credentials(email: str = EMAIL, password: str = PASSWORD) -> Credentials:
    return Credentials(email=email, password=SecretStr(password))


async def session_count(database: Database) -> int:
    async with database.unit_of_work() as session:
        return await session.scalar(select(func.count(AccountSessionRecord.id))) or 0


async def stored_hash(database: Database, account_id: UUID) -> SecretStr:
    async with database.unit_of_work() as session:
        stored = await session.scalar(
            select(PasswordCredentialRecord.password_hash).where(
                PasswordCredentialRecord.account_id == account_id
            )
        )
    assert stored is not None
    return SecretStr(stored)


async def store_hash(database: Database, account_id: UUID, password_hash: str) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            update(PasswordCredentialRecord)
            .where(PasswordCredentialRecord.account_id == account_id)
            .values(password_hash=password_hash)
        )


async def store_outdated_hash(database: Database, account_id: UUID) -> str:
    weaker = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(PASSWORD)
    await store_hash(database, account_id, weaker)
    return weaker


async def delete_account(database: Database) -> None:
    async with database.unit_of_work() as session:
        await session.execute(text("DELETE FROM accounts"))


async def wait_for(event: asyncio.Event) -> None:
    async with asyncio.timeout(20):
        await event.wait()


def held_connection_recorder(
    database: Database,
) -> tuple[list[tuple[str, int]], Callable[[str], None]]:
    held: list[tuple[str, int]] = []
    pool = database.engine.pool

    def record(operation: str) -> None:
        held.append((operation, int(pool.status().split("Checked out connections: ")[1])))

    return held, record


def watch_held_connections(
    monkeypatch: pytest.MonkeyPatch, database: Database
) -> list[tuple[str, int]]:
    held, record = held_connection_recorder(database)
    watch_hashing(monkeypatch, record)
    return held


def after_verification(
    monkeypatch: pytest.MonkeyPatch, happen: Callable[[], Awaitable[object]], times: int = 1
) -> list[bool]:
    outcomes: list[bool] = []

    async def verify_then_happen(password_hash: SecretStr, password: SecretStr) -> bool:
        outcomes.append(await verify_password(password_hash, password))
        if len(outcomes) <= times:
            await happen()
        return outcomes[-1]

    monkeypatch.setattr(accounts, "verify_password", verify_then_happen)
    return outcomes


def hold_session_creation(monkeypatch: pytest.MonkeyPatch) -> tuple[asyncio.Event, asyncio.Event]:
    reached, release = asyncio.Event(), asyncio.Event()

    async def held(
        session: AsyncSession, account_id: UUID, token_hash: SecretBytes, lifetime: timedelta
    ) -> AccountSession:
        reached.set()
        await release.wait()
        return await create_session(session, account_id, token_hash, lifetime)

    monkeypatch.setattr(accounts, "create_session", held)
    return reached, release
