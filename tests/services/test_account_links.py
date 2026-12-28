import asyncio
from collections.abc import AsyncGenerator
from uuid import UUID

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select, update

from applywell.config import Settings
from applywell.db.account_links import delete_expired_links
from applywell.db.connection import Database
from applywell.db.models import AccountEmailRecord, AccountLinkRecord, AccountRecord
from applywell.schemas.account_emails import LinkPurpose
from applywell.schemas.accounts import AccountEmail
from applywell.services.account_emails import new_link
from applywell.services.account_links import AccountLinks, LinkNotUsableError
from applywell.services.accounts import (
    AccountService,
    AddressNotConfirmedError,
    InvalidCredentialsError,
    SignUpClosedError,
)
from applywell.services.password_rules import WeakPasswordError
from tests.account_mail import Mailroom, link_token, open_mailroom
from tests.account_steps import (
    EMAIL,
    LIFETIME,
    OTHER_PASSWORD,
    PASSWORD,
    credentials,
    session_count,
    watch_held_connections,
)

ADDRESS = AccountEmail(email=EMAIL)


@pytest.fixture
def service(database: Database) -> AccountService:
    return AccountService(database, LIFETIME, open_sign_up=True, confirmed_addresses_only=True)


@pytest.fixture
def links(database: Database, service: AccountService) -> AccountLinks:
    return AccountLinks(database, service)


@pytest.fixture
async def mailroom(database: Database, settings: Settings) -> AsyncGenerator[Mailroom]:
    async with open_mailroom(database, settings) as opened:
        yield opened


async def planned(database: Database) -> list[str]:
    async with database.unit_of_work() as session:
        return list(await session.scalars(select(AccountEmailRecord.kind)))


async def account_id_of(database: Database, email: str = EMAIL) -> UUID:
    async with database.unit_of_work() as session:
        found = await session.scalar(select(AccountRecord.id).where(AccountRecord.email == email))
    assert found
    return found


async def link_for(
    database: Database, settings: Settings, purpose: LinkPurpose, email: str = EMAIL
) -> SecretStr:
    account_id = await account_id_of(database, email)
    async with database.unit_of_work() as session:
        link = await new_link(session, account_id, purpose, settings)
    return SecretStr(link.partition("?link=")[2])


async def expire_links(database: Database) -> None:
    async with database.unit_of_work() as session:
        await session.execute(update(AccountLinkRecord).values(expires_at=func.now()))


async def link_count(database: Database) -> int:
    async with database.unit_of_work() as session:
        return await session.scalar(select(func.count(AccountLinkRecord.id))) or 0


async def test_a_new_account_is_used_only_after_its_address_is_confirmed(
    service: AccountService, links: AccountLinks, mailroom: Mailroom, database: Database
) -> None:
    await service.register_unconfirmed(credentials())
    with pytest.raises(AddressNotConfirmedError):
        await service.authenticate(credentials())
    assert await session_count(database) == 0

    token = SecretStr(link_token(await mailroom.deliver_one()))
    assert (await links.account_of(token, "confirm_address")).email == EMAIL
    signed_in = await links.confirm(token, SecretStr(PASSWORD))

    assert signed_in.account.email_verified_at is not None
    assert await service.find_session(signed_in.token)
    assert (await service.authenticate(credentials())).account == signed_in.account


async def test_a_wrong_password_is_refused_before_the_account_is_said_to_wait(
    service: AccountService,
) -> None:
    await service.register_unconfirmed(credentials())

    with pytest.raises(InvalidCredentialsError):
        await service.authenticate(credentials(password=OTHER_PASSWORD))


async def test_a_session_from_before_confirmation_was_needed_opens_nothing_until_then(
    database: Database, service: AccountService, links: AccountLinks, settings: Settings
) -> None:
    local = AccountService(database, LIFETIME, open_sign_up=True)
    signed_in = await local.register(credentials())

    assert await local.find_session(signed_in.token)
    assert await service.find_session(signed_in.token) is None
    await links.confirm(await link_for(database, settings, "confirm_address"), SecretStr(PASSWORD))
    assert await service.find_session(signed_in.token)


async def test_the_link_needs_the_password_and_survives_a_wrong_one(
    service: AccountService, links: AccountLinks, database: Database, settings: Settings
) -> None:
    await service.register_unconfirmed(credentials())
    token = await link_for(database, settings, "confirm_address")

    with pytest.raises(InvalidCredentialsError):
        await links.confirm(token, SecretStr(OTHER_PASSWORD))
    with pytest.raises(AddressNotConfirmedError):
        await service.authenticate(credentials())

    assert await links.confirm(token, SecretStr(PASSWORD))


async def test_a_second_sign_up_changes_nothing_and_only_the_email_differs(
    service: AccountService, links: AccountLinks, database: Database, settings: Settings
) -> None:
    await service.register_unconfirmed(credentials())
    await service.register_unconfirmed(credentials(password=OTHER_PASSWORD))
    assert await planned(database) == ["confirm_address"]

    token = await link_for(database, settings, "confirm_address")
    with pytest.raises(InvalidCredentialsError):
        await links.confirm(token, SecretStr(OTHER_PASSWORD))
    await links.confirm(token, SecretStr(PASSWORD))
    await service.register_unconfirmed(credentials(password=OTHER_PASSWORD))

    assert sorted(await planned(database)) == ["already_registered", "confirm_address"]
    assert await service.authenticate(credentials())


async def test_a_closed_sign_up_waits_for_the_first_confirmed_address(
    database: Database, settings: Settings
) -> None:
    service = AccountService(database, LIFETIME, open_sign_up=False, confirmed_addresses_only=True)
    await service.register_unconfirmed(credentials("persn@example.com"))
    assert await service.sign_up_open()
    await service.register_unconfirmed(credentials())
    await AccountLinks(database, service).confirm(
        await link_for(database, settings, "confirm_address"), SecretStr(PASSWORD)
    )

    assert not await service.sign_up_open()
    with pytest.raises(SignUpClosedError):
        await service.register_unconfirmed(credentials("third@example.com"))


@pytest.mark.parametrize("purpose", ["confirm_address", "reset_password"])
async def test_a_link_is_not_usable_when_unknown_expired_or_for_something_else(
    service: AccountService,
    links: AccountLinks,
    database: Database,
    settings: Settings,
    purpose: LinkPurpose,
) -> None:
    await service.register_unconfirmed(credentials())
    other: LinkPurpose = "reset_password" if purpose == "confirm_address" else "confirm_address"
    expired = await link_for(database, settings, purpose)
    await expire_links(database)
    for_another_use = await link_for(database, settings, other)

    async def use(token: SecretStr) -> object:
        if purpose == "confirm_address":
            return await links.confirm(token, SecretStr(PASSWORD))
        return await links.reset_password(token, SecretStr(OTHER_PASSWORD))

    for token in (
        expired,
        for_another_use,
        SecretStr("unknown"),
        SecretStr(""),
        SecretStr("\ud800"),
    ):
        with pytest.raises(LinkNotUsableError):
            await links.account_of(token, purpose)
        with pytest.raises(LinkNotUsableError):
            await use(token)


async def test_using_one_confirmation_ends_the_others(
    service: AccountService, links: AccountLinks, database: Database, settings: Settings
) -> None:
    await service.register_unconfirmed(credentials())
    first = await link_for(database, settings, "confirm_address")
    second = await link_for(database, settings, "confirm_address")

    await links.confirm(second, SecretStr(PASSWORD))

    for token in (first, second):
        with pytest.raises(LinkNotUsableError):
            await links.confirm(token, SecretStr(PASSWORD))


async def test_a_new_password_ends_sessions_and_links_and_confirms_the_address(
    service: AccountService, links: AccountLinks, database: Database, settings: Settings
) -> None:
    local = AccountService(database, LIFETIME, open_sign_up=True)
    signed_in = await local.register(credentials())
    other = await local.register(credentials("other@example.com"))
    unused = await link_for(database, settings, "reset_password")
    await link_for(database, settings, "confirm_address")
    others = await link_for(database, settings, "reset_password", "other@example.com")
    token = await link_for(database, settings, "reset_password")

    await links.reset_password(token, SecretStr(OTHER_PASSWORD))

    assert await local.find_session(signed_in.token) is None
    assert await local.find_session(other.token)
    assert await link_count(database) == 1
    assert await links.account_of(others, "reset_password")
    with pytest.raises(LinkNotUsableError):
        await links.reset_password(unused, SecretStr(PASSWORD))
    with pytest.raises(InvalidCredentialsError):
        await service.authenticate(credentials())
    assert await service.authenticate(credentials(password=OTHER_PASSWORD))


async def test_a_weak_new_password_leaves_the_link_usable(
    service: AccountService, links: AccountLinks, database: Database, settings: Settings
) -> None:
    await service.register_unconfirmed(credentials())
    token = await link_for(database, settings, "reset_password")

    with pytest.raises(WeakPasswordError):
        await links.reset_password(token, SecretStr("short"))

    assert await links.reset_password(token, SecretStr(OTHER_PASSWORD))


async def test_one_link_used_twice_at_once_works_once(
    service: AccountService, links: AccountLinks, database: Database, settings: Settings
) -> None:
    await service.register_unconfirmed(credentials())
    token = await link_for(database, settings, "reset_password")

    outcomes = await asyncio.gather(
        links.reset_password(token, SecretStr(OTHER_PASSWORD)),
        links.reset_password(token, SecretStr("another lantern phrase entirely")),
        return_exceptions=True,
    )

    assert sum(isinstance(outcome, LinkNotUsableError) for outcome in outcomes) == 1


async def test_a_request_plans_what_fits_the_account_and_nothing_for_a_stranger(
    service: AccountService, links: AccountLinks, database: Database, settings: Settings
) -> None:
    await links.request(ADDRESS, "reset_password")
    await links.request(ADDRESS, "confirm_address")
    assert await planned(database) == []

    await AccountService(database, LIFETIME, open_sign_up=True).register(credentials())
    await links.request(AccountEmail(email="Person@Example.com"), "confirm_address")
    assert await planned(database) == ["confirm_address"]

    await links.confirm(await link_for(database, settings, "confirm_address"), SecretStr(PASSWORD))
    await links.request(ADDRESS, "confirm_address")
    await links.request(ADDRESS, "reset_password")
    assert sorted(await planned(database)) == [
        "already_registered",
        "confirm_address",
        "reset_password",
    ]


async def test_expired_links_are_cleared_away(
    service: AccountService, database: Database, settings: Settings
) -> None:
    await service.register_unconfirmed(credentials())
    await link_for(database, settings, "reset_password")
    await expire_links(database)
    await link_for(database, settings, "confirm_address")

    async with database.unit_of_work() as session:
        await delete_expired_links(session)

    assert await link_count(database) == 1


async def test_no_connection_is_held_while_a_password_is_hashed(
    service: AccountService,
    links: AccountLinks,
    database: Database,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = watch_held_connections(monkeypatch, database)
    await service.register_unconfirmed(credentials())
    await links.confirm(await link_for(database, settings, "confirm_address"), SecretStr(PASSWORD))
    await links.reset_password(
        await link_for(database, settings, "reset_password"), SecretStr(OTHER_PASSWORD)
    )

    assert len(held) == 3
    assert {connections for _, connections in held} == {0}
