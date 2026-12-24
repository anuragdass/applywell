import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import uuid7

import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from applywell.db.account_sessions import create_session
from applywell.db.accounts import (
    AccountExistsError,
    PasswordCredentialNotFoundError,
    create_account,
    find_password_account,
    lock_password_credential,
    renew_password_hash,
    replace_password_hash,
)
from applywell.db.connection import Database
from applywell.db.models import AccountRecord, AccountSessionRecord, PasswordCredentialRecord
from applywell.schemas.accounts import Account, AccountEmail, NewAccount
from applywell.services.session_tokens import new_session_token

HASH = SecretStr("$argon2id$stored-hash")
EMAIL = "person@example.com"


async def register(database: Database, email: str = EMAIL) -> Account:
    async with database.unit_of_work() as session:
        return await create_account(session, NewAccount(email=email, password_hash=HASH))


async def test_an_account_is_stored_in_lower_case_with_its_credential(database: Database) -> None:
    created = await register(database, "  Person@Example.COM ")

    async with database.unit_of_work() as session:
        found = await find_password_account(session, AccountEmail(email=" PERSON@example.com"))

    assert found is not None
    assert found.account == created
    assert created.email == EMAIL
    assert created.email_verified_at is None
    assert created.id.version == 7
    assert found.password_hash.get_secret_value() == HASH.get_secret_value()
    assert HASH.get_secret_value() not in repr(found)


async def test_an_unknown_email_finds_nothing(database: Database) -> None:
    await register(database)

    async with database.unit_of_work() as session:
        assert await find_password_account(session, AccountEmail(email="other@example.com")) is None


@pytest.mark.parametrize("email", ["", "   ", "a" * 243 + "@example.com"])
def test_an_email_outside_the_length_limits_is_refused(email: str) -> None:
    with pytest.raises(ValidationError) as error:
        NewAccount(email=email, password_hash=HASH)

    assert HASH.get_secret_value() not in str(error.value)


def to_create(email: str) -> AccountEmail:
    return NewAccount(email=email, password_hash=HASH)


def to_find(email: str) -> AccountEmail:
    return AccountEmail(email=email)


@pytest.mark.parametrize(
    "email",
    ["a\x00@example.com", "a\ud800@example.com", "\x1c", "\x00", "\x1cperson@example.com"],
    ids=["nul", "lone surrogate", "control only", "nul only", "leading control"],
)
@pytest.mark.parametrize("build", [to_create, to_find], ids=["create", "find"])
def test_bad_email_text_is_refused_before_it_reaches_the_database(
    email: str, build: Callable[[str], AccountEmail]
) -> None:
    with pytest.raises(ValidationError) as error:
        build(email)

    assert "example.com" not in str(error.value)


async def test_composed_and_decomposed_forms_of_an_email_are_one_account(
    database: Database,
) -> None:
    created = await register(database, "jos\u00e9@example.com")

    with pytest.raises(AccountExistsError):
        await register(database, "JOSE\u0301@example.com")
    async with database.unit_of_work() as session:
        found = await find_password_account(session, AccountEmail(email="jose\u0301@example.com"))

    assert found is not None
    assert found.account == created


@pytest.mark.parametrize(
    ("capitals", "small"),
    [
        ("H\u0331", "\u1e96"),
        ("J\u030c", "\u01f0"),
        ("T\u0308", "\u1e97"),
        ("W\u030a", "\u1e98"),
        ("Y\u030a", "\u1e99"),
        ("\u0399\u0308\u0301", "\u0390"),
    ],
)
async def test_a_capital_without_a_composed_form_is_the_same_account(
    database: Database, capitals: str, small: str
) -> None:
    created = await register(database, f"{capitals}@example.com")

    with pytest.raises(AccountExistsError):
        await register(database, f"{small}@example.com")
    async with database.unit_of_work() as session:
        for spelling in (capitals, small):
            found = await find_password_account(
                session, AccountEmail(email=f"{spelling}@example.com")
            )
            assert found is not None
            assert found.account == created
    assert created.email == f"{small}@example.com"


def test_the_email_length_limit_counts_the_composed_text() -> None:
    assert len(AccountEmail(email="e\u0301" * 254).email) == 254


def test_an_email_does_not_appear_in_repr() -> None:
    account = Account(id=uuid7(), email=EMAIL, email_verified_at=None, created_at=datetime.now(UTC))

    for shown in (account, AccountEmail(email=EMAIL), NewAccount(email=EMAIL, password_hash=HASH)):
        assert EMAIL not in repr(shown)


async def test_the_longest_email_is_stored(database: Database) -> None:
    email = "a" * 242 + "@example.com"

    assert (await register(database, email)).email == email


async def test_an_email_in_another_letter_case_is_refused(database: Database) -> None:
    await register(database)

    async with database.unit_of_work() as session:
        with pytest.raises(AccountExistsError) as error:
            await create_account(
                session, NewAccount(email="PERSON@EXAMPLE.COM", password_hash=HASH)
            )
        assert await find_password_account(session, AccountEmail(email=EMAIL)) is not None

    assert EMAIL not in str(error.value).lower()


async def test_of_two_racing_registrations_one_is_refused(database: Database) -> None:
    first_inserted = asyncio.Event()
    release = asyncio.Event()

    async def first() -> None:
        async with database.unit_of_work() as session:
            await create_account(session, NewAccount(email=EMAIL, password_hash=HASH))
            first_inserted.set()
            await release.wait()

    holding = asyncio.create_task(first())
    await first_inserted.wait()
    second = asyncio.create_task(register(database, EMAIL.upper()))
    done, _ = await asyncio.wait({second}, timeout=0.5)
    assert not done
    release.set()
    await holding

    with pytest.raises(AccountExistsError):
        await second
    async with database.unit_of_work() as session:
        assert await session.scalar(select(func.count()).select_from(AccountRecord)) == 1
        assert await session.scalar(select(func.count(PasswordCredentialRecord.account_id))) == 1


@pytest.mark.parametrize("email", ["Person@x.org", ""], ids=["upper case", "empty"])
async def test_the_database_refuses_an_email_that_is_not_normalised(
    database: Database, email: str
) -> None:
    with pytest.raises(IntegrityError, match="ck_accounts_email_normalised"):
        async with database.unit_of_work() as session:
            await session.execute(
                text("INSERT INTO accounts (email) VALUES (:email)"), {"email": email}
            )


async def test_a_password_hash_can_be_replaced(database: Database) -> None:
    account = await register(database)
    replacement = SecretStr("$argon2id$newer-hash")

    async with database.unit_of_work() as session:
        await replace_password_hash(session, account.id, replacement)

    async with database.unit_of_work() as session:
        found = await find_password_account(session, AccountEmail(email=EMAIL))
        updated_at = await session.scalar(select(PasswordCredentialRecord.updated_at))

    assert found is not None
    assert found.password_hash.get_secret_value() == replacement.get_secret_value()
    assert updated_at is not None
    assert updated_at > account.created_at


async def test_replacing_the_hash_of_an_unknown_account_is_an_error(database: Database) -> None:
    async with database.unit_of_work() as session:
        with pytest.raises(PasswordCredentialNotFoundError):
            await replace_password_hash(session, uuid7(), HASH)


async def stored_hash(database: Database) -> str:
    async with database.unit_of_work() as session:
        found = await find_password_account(session, AccountEmail(email=EMAIL))
    assert found is not None
    return found.password_hash.get_secret_value()


async def renew(database: Database, account: Account, renewed_hash: SecretStr) -> bool:
    async with database.unit_of_work() as session:
        return await renew_password_hash(
            session, account.id, verified_hash=HASH, renewed_hash=renewed_hash
        )


async def test_an_outdated_hash_is_renewed_while_it_is_still_stored(database: Database) -> None:
    account = await register(database)
    renewed = SecretStr("$argon2id$renewed-hash")

    assert await renew(database, account, renewed)
    assert not await renew(database, account, SecretStr("$argon2id$late-renewal"))
    assert await stored_hash(database) == renewed.get_secret_value()


async def test_a_renewal_racing_a_password_change_does_not_restore_the_old_password(
    database: Database,
) -> None:
    account = await register(database)
    changed = SecretStr("$argon2id$changed-password")
    replaced = asyncio.Event()
    release = asyncio.Event()

    async def change_password() -> None:
        async with database.unit_of_work() as session:
            await replace_password_hash(session, account.id, changed)
            replaced.set()
            await release.wait()

    changing = asyncio.create_task(change_password())
    await replaced.wait()
    renewing = asyncio.create_task(renew(database, account, SecretStr("$argon2id$renewed-hash")))
    done, _ = await asyncio.wait({renewing}, timeout=0.5)
    assert not done
    release.set()
    await changing

    assert not await renewing
    assert await stored_hash(database) == changed.get_secret_value()


async def test_deleting_an_account_removes_what_belongs_to_it(database: Database) -> None:
    account = await register(database)
    async with database.unit_of_work() as session:
        await create_session(
            session, account.id, new_session_token().token_hash, timedelta(hours=1)
        )

    async with database.unit_of_work() as session:
        await session.execute(text("DELETE FROM accounts"))

    async with database.unit_of_work() as session:
        assert await session.scalar(select(func.count(PasswordCredentialRecord.account_id))) == 0
        assert await session.scalar(select(func.count(AccountSessionRecord.id))) == 0


async def test_the_credential_is_locked_only_while_the_hash_is_the_stored_one(
    database: Database,
) -> None:
    account = await register(database)

    async with database.unit_of_work() as session:
        assert await lock_password_credential(session, account.id, HASH)
        assert not await lock_password_credential(session, account.id, SecretStr("other"))
        assert not await lock_password_credential(session, uuid7(), HASH)
