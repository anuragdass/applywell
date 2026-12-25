import asyncio
import logging
from datetime import timedelta
from uuid import UUID

import pytest
from pydantic import SecretBytes, SecretStr
from sqlalchemy import select

from applywell.db.account_sessions import (
    SessionTokenExistsError,
    create_session,
    delete_expired_sessions,
    end_account_sessions,
    end_session,
    find_live_session,
    is_live_session,
)
from applywell.db.accounts import create_account
from applywell.db.connection import Database
from applywell.db.models import AccountSessionRecord
from applywell.schemas.accounts import Account, AccountSession, NewAccount
from applywell.services.session_tokens import new_session_token
from tests.conftest import eventually, is_blocked_on_a_lock

HOUR = timedelta(hours=1)


async def register(database: Database, email: str = "person@example.com") -> Account:
    async with database.unit_of_work() as session:
        return await create_account(
            session, NewAccount(email=email, password_hash=SecretStr("hash"))
        )


async def sign_in(
    database: Database, account: Account, lifetime: timedelta = HOUR
) -> tuple[SecretBytes, AccountSession]:
    token_hash = new_session_token().token_hash
    async with database.unit_of_work() as session:
        return token_hash, await create_session(session, account.id, token_hash, lifetime)


async def is_live(database: Database, token_hash: SecretBytes) -> bool:
    async with database.unit_of_work() as session:
        return await find_live_session(session, token_hash) is not None


async def test_a_live_session_is_found_with_its_account(database: Database) -> None:
    account = await register(database)
    token_hash, created = await sign_in(database, account)

    async with database.unit_of_work() as session:
        found = await find_live_session(session, token_hash)

    assert found is not None
    assert found.account == account
    assert found.session == created
    assert created.id.version == 7
    assert created.expires_at - created.created_at == HOUR
    assert repr(token_hash.get_secret_value()) not in repr(found)


async def test_a_repeated_token_hash_is_refused_without_naming_it(database: Database) -> None:
    account = await register(database)
    token_hash, first = await sign_in(database, account)

    async with database.unit_of_work() as session:
        with pytest.raises(SessionTokenExistsError) as error:
            await create_session(session, account.id, token_hash, HOUR)
        found = await find_live_session(session, token_hash)

    assert found is not None
    assert found.session == first
    assert token_hash.get_secret_value().hex() not in str(error.value)


async def test_an_unknown_token_finds_nothing(database: Database) -> None:
    await sign_in(database, await register(database))

    assert not await is_live(database, new_session_token().token_hash)


async def test_an_expired_session_is_never_returned(database: Database) -> None:
    account = await register(database)
    expired, _ = await sign_in(database, account, timedelta(seconds=-1))
    expiring_now, _ = await sign_in(database, account, timedelta(0))

    assert not await is_live(database, expired)
    assert not await is_live(database, expiring_now)


async def test_a_session_is_live_only_for_its_own_account(database: Database) -> None:
    account = await register(database)
    other = await register(database, "other@example.com")
    _, created = await sign_in(database, account)

    async with database.unit_of_work() as session:
        assert await is_live_session(session, created)
        assert not await is_live_session(
            session, created.model_copy(update={"account_id": other.id})
        )


async def test_ending_one_session_leaves_the_others(database: Database) -> None:
    account = await register(database)
    ended_hash, ended = await sign_in(database, account)
    other_hash, _ = await sign_in(database, account)

    async with database.unit_of_work() as session:
        await end_session(session, ended.id)

    assert not await is_live(database, ended_hash)
    assert await is_live(database, other_hash)


async def test_ending_all_sessions_leaves_other_accounts_alone(database: Database) -> None:
    account = await register(database)
    other = await register(database, "other@example.com")
    first, _ = await sign_in(database, account)
    second, _ = await sign_in(database, account)
    others, _ = await sign_in(database, other)

    async with database.unit_of_work() as session:
        await end_account_sessions(session, account.id)

    assert not await is_live(database, first)
    assert not await is_live(database, second)
    assert await is_live(database, others)


async def test_the_session_in_use_can_be_kept(database: Database) -> None:
    account = await register(database)
    other = await register(database, "other@example.com")
    kept_hash, kept = await sign_in(database, account)
    ended, _ = await sign_in(database, account)
    others, _ = await sign_in(database, other)

    async with database.unit_of_work() as session:
        await end_account_sessions(session, account.id, keep=kept.id)

    assert await is_live(database, kept_hash)
    assert not await is_live(database, ended)
    assert await is_live(database, others)


async def test_pruning_removes_only_expired_sessions(database: Database) -> None:
    account = await register(database)
    await sign_in(database, account, timedelta(seconds=-1))
    _, live = await sign_in(database, account)

    async with database.unit_of_work() as session:
        await delete_expired_sessions(session)

    async with database.unit_of_work() as session:
        assert list(await session.scalars(select(AccountSessionRecord.id))) == [live.id]


async def stored_session_ids(database: Database) -> set[UUID]:
    async with database.unit_of_work() as session:
        return set(await session.scalars(select(AccountSessionRecord.id)))


async def prune(database: Database) -> None:
    async with database.unit_of_work() as session:
        await delete_expired_sessions(session)


async def test_pruning_does_not_read_the_removed_rows_back(
    database: Database, caplog: pytest.LogCaptureFixture
) -> None:
    await sign_in(database, await register(database), timedelta(seconds=-1))
    caplog.set_level(logging.INFO, logger="sqlalchemy.engine")

    await prune(database)

    [deletion] = [message for message in caplog.messages if message.startswith("DELETE")]
    assert "RETURNING" not in deletion


async def test_pruning_with_nothing_expired_removes_nothing(database: Database) -> None:
    _, live = await sign_in(database, await register(database))

    await prune(database)

    assert await stored_session_ids(database) == {live.id}


async def test_pruning_skips_a_locked_session_and_removes_it_next_time(
    database: Database,
) -> None:
    account = await register(database)
    _, locked = await sign_in(database, account, timedelta(seconds=-1))
    await sign_in(database, account, timedelta(seconds=-1))
    _, live = await sign_in(database, account)

    async with database.unit_of_work() as session:
        await session.execute(
            select(AccountSessionRecord.id)
            .where(AccountSessionRecord.id == locked.id)
            .with_for_update()
        )
        async with asyncio.timeout(5):
            await prune(database)
        assert await stored_session_ids(database) == {locked.id, live.id}
    await prune(database)

    assert await stored_session_ids(database) == {live.id}


async def test_ending_sessions_waits_for_a_prune_that_never_waits_for_it(
    database: Database,
) -> None:
    account = await register(database)
    await sign_in(database, account, timedelta(seconds=-1))
    await sign_in(database, account)

    async def end_all() -> None:
        async with database.unit_of_work() as session:
            await end_account_sessions(session, account.id)

    async with database.unit_of_work() as session:
        await delete_expired_sessions(session)
        ending = asyncio.create_task(end_all())
        await eventually(lambda: is_blocked_on_a_lock(database))
    await ending

    assert await stored_session_ids(database) == set()
