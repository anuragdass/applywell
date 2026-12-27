import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from pydantic import SecretBytes
from sqlalchemy import delete, func, select, text, update

from applywell.db.account_sessions import create_session, end_session
from applywell.db.connection import Database
from applywell.db.models import PushKeyRecord, PushSubscriptionRecord
from applywell.db.push_subscriptions import (
    StoredSubscription,
    delete_settled_subscription,
    delete_subscription,
    find_subscription,
    keep_private_key,
    renew_subscription,
    save_subscription,
)
from applywell.schemas.accounts import Account, AccountSession, LiveSession
from applywell.services.accounts import AccountService
from tests.conftest import (
    add_account,
    delete_account,
    eventually,
    expire_sessions,
    is_blocked_on_a_lock,
)
from tests.push_service import Browser

LIMIT = 3


async def signed_in(database: Database, account_id: UUID) -> AccountSession:
    async with database.unit_of_work() as session:
        token_hash = SecretBytes(uuid4().bytes * 2)
        return await create_session(session, account_id, token_hash, timedelta(hours=1))


def live(account_session: AccountSession) -> LiveSession:
    account = Account(
        id=account_session.account_id,
        email="person@example.com",
        email_verified_at=None,
        created_at=account_session.created_at,
    )
    return LiveSession(account=account, session=account_session)


async def save(
    database: Database,
    account_id: UUID,
    browser: Browser,
    known_as: UUID | None = None,
    *,
    server_key: str = "key",
) -> UUID:
    known_as = known_as or uuid4()
    account_session = await signed_in(database, account_id)
    async with database.unit_of_work() as session:
        assert await save_subscription(
            session, account_session, known_as, kept(browser, server_key), limit=LIMIT
        )
    return known_as


async def stored(database: Database) -> list[tuple[UUID, str]]:
    async with database.unit_of_work() as session:
        rows = await session.execute(
            select(PushSubscriptionRecord.account_id, PushSubscriptionRecord.endpoint).order_by(
                PushSubscriptionRecord.created_at
            )
        )
        return [(account, endpoint) for account, endpoint in rows]


def kept(browser: Browser, server_key: str = "key") -> StoredSubscription:
    return StoredSubscription(subscription=browser.subscription, server_key=server_key)


def browser(number: int) -> Browser:
    return Browser(endpoint=f"https://fcm.googleapis.com/fcm/send/{number}")


async def test_a_browser_turned_on_twice_is_kept_once(database: Database, account_id: UUID) -> None:
    this_browser, one = uuid4(), browser(1)

    await asyncio.gather(
        save(database, account_id, one, this_browser),
        save(database, account_id, one, this_browser),
    )

    assert await stored(database) == [(account_id, one.endpoint)]


async def test_an_address_is_known_by_the_browser_that_saved_it_last(
    database: Database, account_id: UUID
) -> None:
    one, later = browser(1), uuid4()
    await save(database, account_id, one)

    await save(database, account_id, one, later)

    async with database.unit_of_work() as session:
        assert await find_subscription(session, account_id, later)
    assert await stored(database) == [(account_id, one.endpoint)]


async def test_an_address_belongs_to_the_account_that_saved_it_last(
    database: Database, account_id: UUID
) -> None:
    other = await add_account(database, "other@example.com")
    await save(database, account_id, browser(1))

    await save(database, other, browser(1))

    assert await stored(database) == [(other, browser(1).endpoint)]


async def test_what_the_browser_was_known_by_is_replaced(
    database: Database, account_id: UUID
) -> None:
    other = await add_account(database, "other@example.com")
    old = await save(database, other, browser(1))

    await save(database, account_id, browser(2), known_as=old)

    assert await stored(database) == [(account_id, browser(2).endpoint)]


async def test_only_the_newest_of_an_accounts_browsers_are_kept(
    database: Database, account_id: UUID
) -> None:
    browsers = [browser(number) for number in (1, 2, 3, 4)]
    for one in browsers[:3]:
        await save(database, account_id, one)
    await save(database, account_id, browsers[0])

    await save(database, account_id, browsers[3])

    assert [endpoint for _, endpoint in await stored(database)] == [
        browsers[number].endpoint for number in (2, 0, 3)
    ]


async def test_turning_on_drops_the_accounts_browsers_of_other_keys_only(
    database: Database, account_id: UUID
) -> None:
    other = await add_account(database, "other@example.com")
    await save(database, account_id, browser(1), server_key="old")
    await save(database, other, browser(2), server_key="old")

    await save(database, account_id, browser(3), server_key="new")

    assert await stored(database) == [
        (other, browser(2).endpoint),
        (account_id, browser(3).endpoint),
    ]


async def test_a_session_that_has_ended_keeps_nothing(database: Database, account_id: UUID) -> None:
    account_session = await signed_in(database, account_id)
    await expire_sessions(database)

    async with database.unit_of_work() as session:
        assert not await save_subscription(
            session, account_session, uuid4(), kept(browser(1)), limit=LIMIT
        )

    assert await stored(database) == []


async def test_signing_out_while_alerts_are_turned_on_leaves_nothing(
    database: Database, account_id: UUID
) -> None:
    accounts = AccountService(database, timedelta(hours=1), open_sign_up=True)
    account_session = await signed_in(database, account_id)
    this_browser = uuid4()

    async with database.unit_of_work() as session:
        assert await save_subscription(
            session, account_session, this_browser, kept(browser(1)), limit=LIMIT
        )
        signing_out = asyncio.create_task(accounts.end_session(account_session.id, this_browser))
        await eventually(lambda: is_blocked_on_a_lock(database))
    await signing_out

    assert await stored(database) == []


@pytest.mark.parametrize("known", [True, False], ids=["this browser", "a browser without a name"])
async def test_signing_out_elsewhere_ends_the_alerts_of_other_browsers_only(
    database: Database, account_id: UUID, known: bool
) -> None:
    accounts = AccountService(database, timedelta(hours=1), open_sign_up=True)
    stranger = await add_account(database, "other@example.com")
    here = await save(database, account_id, browser(1))
    await save(database, account_id, browser(2))
    await save(database, stranger, browser(3))
    signed_in_here = live(await signed_in(database, account_id))

    await accounts.end_other_sessions(signed_in_here, browser=here if known else None)

    mine = [(account_id, browser(1).endpoint)] if known else []
    assert await stored(database) == [*mine, (stranger, browser(3).endpoint)]


async def test_signing_out_elsewhere_ends_alerts_that_are_just_being_turned_on(
    database: Database, account_id: UUID
) -> None:
    accounts = AccountService(database, timedelta(hours=1), open_sign_up=True)
    signed_in_here = live(await signed_in(database, account_id))
    elsewhere = await signed_in(database, account_id)

    async with database.unit_of_work() as session:
        assert await save_subscription(session, elsewhere, uuid4(), kept(browser(1)), limit=LIMIT)
        ending = asyncio.create_task(accounts.end_other_sessions(signed_in_here, browser=None))
        await eventually(lambda: is_blocked_on_a_lock(database))
    await ending

    assert await stored(database) == []


async def test_turning_alerts_on_while_signing_out_keeps_nothing(
    database: Database, account_id: UUID
) -> None:
    account_session = await signed_in(database, account_id)
    this_browser = uuid4()

    async def turn_on() -> bool:
        async with database.unit_of_work() as session:
            return await save_subscription(
                session, account_session, this_browser, kept(browser(1)), limit=LIMIT
            )

    async with database.unit_of_work() as session:
        await end_session(session, account_session.id)
        await delete_subscription(session, this_browser)
        turning_on = asyncio.create_task(turn_on())
        await eventually(lambda: is_blocked_on_a_lock(database))

    assert not await turning_on
    assert await stored(database) == []


async def row_version(database: Database) -> str:
    async with database.unit_of_work() as session:
        return str(await session.scalar(text("SELECT xmin::text FROM push_subscriptions")))


async def test_renewing_keeps_the_id_and_never_adds_one(
    database: Database, account_id: UUID
) -> None:
    other = await add_account(database, "other@example.com")
    first = await save(database, account_id, browser(1))
    changed = browser(2)

    async with database.unit_of_work() as session:
        await renew_subscription(session, other, first, kept(browser(9)))
        await renew_subscription(session, account_id, uuid4(), kept(browser(8)))
        await renew_subscription(session, account_id, first, kept(changed))
        found = await find_subscription(session, account_id, first)

    assert found
    assert found.subscription == changed.subscription
    assert await stored(database) == [(account_id, changed.endpoint)]


async def test_renewing_what_has_not_changed_writes_nothing(
    database: Database, account_id: UUID
) -> None:
    one = browser(1)
    this_browser = await save(database, account_id, one)
    written = await row_version(database)

    async with database.unit_of_work() as session:
        await renew_subscription(session, account_id, this_browser, kept(one))

    assert await row_version(database) == written


@pytest.mark.parametrize(("age", "removed"), [(11, True), (8, False)])
async def test_only_a_settled_subscription_is_deleted_as_gone(
    database: Database, account_id: UUID, age: int, removed: bool
) -> None:
    this_browser = await save(database, account_id, browser(1))
    async with database.unit_of_work() as session:
        await session.execute(
            update(PushSubscriptionRecord).values(created_at=func.now() - timedelta(seconds=age))
        )

    async with database.unit_of_work() as session:
        assert await delete_settled_subscription(session, this_browser, 10) is removed

    assert len(await stored(database)) == (0 if removed else 1)


async def test_a_deleted_account_leaves_no_subscription(
    database: Database, account_id: UUID
) -> None:
    await save(database, account_id, browser(1))

    await delete_account(database, account_id)

    assert await stored(database) == []


async def test_two_processes_making_the_local_key_end_up_with_one(database: Database) -> None:
    async with database.unit_of_work() as session:
        await session.execute(delete(PushKeyRecord))

    async def keep(key: str) -> str:
        async with database.unit_of_work() as session:
            return await keep_private_key(session, key)

    first, second = await asyncio.gather(keep("one"), keep("two"))

    assert first == second
    async with database.unit_of_work() as session:
        assert await session.scalar(select(func.count()).select_from(PushKeyRecord)) == 1
        await session.execute(delete(PushKeyRecord))
