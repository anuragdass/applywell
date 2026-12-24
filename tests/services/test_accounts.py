import asyncio
import contextlib
import logging
import threading
import traceback
from collections.abc import AsyncGenerator, Awaitable, Callable
from datetime import timedelta
from typing import Literal
from uuid import UUID

import pytest
from argon2 import PasswordHasher, extract_parameters, profiles
from argon2.exceptions import HashingError, VerificationError
from pydantic import SecretBytes, SecretStr
from sqlalchemy import exc, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.config import Settings
from applywell.db.account_sessions import create_session, end_account_sessions
from applywell.db.accounts import (
    AccountExistsError,
    create_account,
    replace_password_hash,
)
from applywell.db.connection import DATABASE_UNAVAILABLE, Database
from applywell.db.models import AccountRecord, AccountSessionRecord, PasswordCredentialRecord
from applywell.schemas.accounts import (
    Account,
    AccountSession,
    Credentials,
    NewAccount,
    PasswordProblem,
    SignedIn,
)
from applywell.services import accounts, passwords
from applywell.services.accounts import (
    AccountService,
    InvalidCredentialsError,
    SignUpClosedError,
)
from applywell.services.password_rules import WeakPasswordError, check_new_password
from applywell.services.passwords import (
    MAX_PASSWORD_LENGTH,
    PasswordHashingUnavailableError,
    UnreadablePasswordHashError,
    hash_password,
    needs_renewal,
    verify_password,
)
from applywell.services.session_tokens import new_session_token
from tests.conftest import TEST_APPLICATION_NAME, add_account
from tests.hashing import watch_hashing
from tests.tcp_link import TcpLink

EMAIL = "person@example.com"
PASSWORD = "plum caf\u00e9 orbit seventeen"
OTHER_PASSWORD = "a completely different phrase"
LIFETIME = timedelta(hours=1)


def credentials(email: str = EMAIL, password: str = PASSWORD) -> Credentials:
    return Credentials(email=email, password=SecretStr(password))


@pytest.fixture
def service(database: Database) -> AccountService:
    return AccountService(database, LIFETIME, open_sign_up=False)


@pytest.fixture
def open_service(database: Database) -> AccountService:
    return AccountService(database, LIFETIME, open_sign_up=True)


async def session_count(database: Database) -> int:
    async with database.unit_of_work() as session:
        return await session.scalar(select(func.count(AccountSessionRecord.id))) or 0


async def account_count(database: Database) -> int:
    async with database.unit_of_work() as session:
        return await session.scalar(select(func.count(AccountRecord.id))) or 0


async def stored_hash(database: Database) -> SecretStr:
    async with database.unit_of_work() as session:
        stored = await session.scalar(select(PasswordCredentialRecord.password_hash))
    assert stored is not None
    return SecretStr(stored)


async def store_hash(database: Database, account_id: UUID, password_hash: str) -> None:
    async with database.unit_of_work() as session:
        await replace_password_hash(session, account_id, SecretStr(password_hash))


async def store_outdated_hash(database: Database, account_id: UUID) -> str:
    weaker = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(PASSWORD)
    await store_hash(database, account_id, weaker)
    return weaker


async def apply_password_change(
    session: AsyncSession, account_id: UUID, changed: SecretStr
) -> None:
    # The account is locked first, or the change can deadlock with a deletion.
    await session.execute(
        select(AccountRecord.id)
        .where(AccountRecord.id == account_id)
        .with_for_update(read=True, key_share=True)
    )
    await replace_password_hash(session, account_id, changed)
    await end_account_sessions(session, account_id)


async def change_password(database: Database, account_id: UUID, changed: SecretStr) -> None:
    async with database.unit_of_work() as session:
        await apply_password_change(session, account_id, changed)


async def delete_account(database: Database) -> None:
    async with database.unit_of_work() as session:
        await session.execute(text("DELETE FROM accounts"))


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


async def test_registration_signs_the_person_in(
    service: AccountService, database: Database
) -> None:
    registered = await service.register(credentials(" Person@Example.COM "))

    found = await service.find_session(registered.token)

    assert found is not None
    assert found.account == registered.account
    assert found.session == registered.session
    assert registered.account.email == EMAIL
    assert registered.session.expires_at - registered.session.created_at == LIFETIME
    assert await verify_password(await stored_hash(database), SecretStr(PASSWORD))


@pytest.mark.parametrize("email", [EMAIL, "PERSON@EXAMPLE.COM", " Person@example.com "])
@pytest.mark.parametrize("password", [PASSWORD, "plum cafe\u0301 orbit seventeen"])
async def test_a_registered_person_can_sign_in(
    service: AccountService, email: str, password: str
) -> None:
    registered = await service.register(credentials())

    signed_in = await service.authenticate(credentials(email, password))

    assert signed_in.account == registered.account
    assert signed_in.session.id != registered.session.id
    assert signed_in.token.get_secret_value() != registered.token.get_secret_value()
    found = await service.find_session(signed_in.token)
    assert found is not None
    assert found.session == signed_in.session


async def test_an_ended_session_is_gone_and_the_others_stay(service: AccountService) -> None:
    registered = await service.register(credentials())
    signed_in = await service.authenticate(credentials())

    await service.end_session(signed_in.session.id)

    assert await service.find_session(signed_in.token) is None
    assert await service.find_session(registered.token) is not None


async def test_a_session_ends_when_it_expires(database: Database) -> None:
    brief = AccountService(database, timedelta(seconds=1), open_sign_up=False)
    registered = await brief.register(credentials())
    assert await brief.find_session(registered.token) is not None

    await asyncio.sleep(1.1)

    assert await brief.find_session(registered.token) is None


@pytest.mark.parametrize("token", ["", "not-a-token", "odd\ud800"])
async def test_an_unknown_token_finds_no_session(service: AccountService, token: str) -> None:
    await service.register(credentials())

    assert await service.find_session(SecretStr(token)) is None


async def test_a_weak_password_creates_nothing(service: AccountService, database: Database) -> None:
    with pytest.raises(WeakPasswordError) as error:
        await service.register(credentials(password="person12345!"))

    assert PasswordProblem.MATCHES_EMAIL in error.value.problems
    assert await account_count(database) == 0


@pytest.mark.parametrize("email", [EMAIL.upper(), "second@example.com"])
async def test_only_the_first_account_can_be_created_and_refusing_costs_no_hash(
    service: AccountService, database: Database, monkeypatch: pytest.MonkeyPatch, email: str
) -> None:
    assert await service.sign_up_open()
    await service.register(credentials())
    work: list[str] = []
    watch_hashing(monkeypatch, work.append)

    with pytest.raises(SignUpClosedError):
        await service.register(credentials(email, OTHER_PASSWORD))

    assert not await service.sign_up_open()
    assert work == []
    assert await account_count(database) == 1
    assert await session_count(database) == 1


async def test_two_registrations_at_once_create_one_account(
    service: AccountService, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    both_creating = asyncio.Event()
    creating: list[NewAccount] = []

    async def create_when_joined(session: AsyncSession, new_account: NewAccount) -> Account:
        creating.append(new_account)
        if len(creating) == 2:
            both_creating.set()
        # Unprotected, both get here; protected, the second waits for the first to commit.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(both_creating.wait(), 1)
        return await create_account(session, new_account)

    monkeypatch.setattr(accounts, "create_account", create_when_joined)

    outcomes = await asyncio.gather(
        service.register(credentials()),
        service.register(credentials("second@example.com", OTHER_PASSWORD)),
        return_exceptions=True,
    )

    assert sorted(type(outcome).__name__ for outcome in outcomes) == sorted(
        [SignedIn.__name__, SignUpClosedError.__name__]
    )
    assert await account_count(database) == 1
    assert await session_count(database) == 1


@pytest.mark.parametrize("existing", [0, 1, 2])
@pytest.mark.parametrize("open_sign_up", [False, True], ids=["first_account", "open"])
async def test_who_may_register_follows_the_setting_and_the_number_of_accounts(
    database: Database, open_sign_up: bool, existing: int
) -> None:
    for number in range(existing):
        await add_account(database, f"earlier{number}@example.com")
    service = AccountService(database, LIFETIME, open_sign_up=open_sign_up)
    allowed = open_sign_up or existing == 0

    assert await service.has_accounts() is (existing > 0)
    assert await service.sign_up_open() is allowed
    if allowed:
        await service.register(credentials())
    else:
        with pytest.raises(SignUpClosedError):
            await service.register(credentials())
    assert await account_count(database) == existing + allowed


async def test_open_sign_up_takes_no_installation_wide_lock(
    open_service: AccountService, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_lock(_: AsyncSession) -> None:
        raise AssertionError("the creation lock was taken")

    monkeypatch.setattr(accounts, "lock_account_creation", no_lock)

    await open_service.register(credentials())
    await open_service.register(credentials("second@example.com"))

    assert await account_count(database) == 2


async def test_the_same_address_registered_twice_at_once_creates_one_account(
    open_service: AccountService, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    both_creating = asyncio.Event()
    creating: list[NewAccount] = []

    async def create_when_joined(session: AsyncSession, new_account: NewAccount) -> Account:
        creating.append(new_account)
        if len(creating) == 2:
            both_creating.set()
        await both_creating.wait()
        return await create_account(session, new_account)

    monkeypatch.setattr(accounts, "create_account", create_when_joined)

    outcomes = await asyncio.gather(
        open_service.register(credentials()),
        open_service.register(credentials(EMAIL.upper(), OTHER_PASSWORD)),
        return_exceptions=True,
    )

    assert sorted(type(outcome).__name__ for outcome in outcomes) == sorted(
        [SignedIn.__name__, AccountExistsError.__name__]
    )
    assert EMAIL not in "".join(repr(outcome) for outcome in outcomes)
    assert await account_count(database) == 1
    assert await session_count(database) == 1


async def test_closing_sign_up_keeps_every_account_that_exists(
    open_service: AccountService, service: AccountService, database: Database
) -> None:
    emails = (EMAIL, "second@example.com")
    for email in emails:
        await open_service.register(credentials(email))

    for email in emails:
        assert (await service.authenticate(credentials(email))).account.email == email
    with pytest.raises(SignUpClosedError):
        await service.register(credentials("third@example.com"))
    assert await account_count(database) == 2


async def test_the_rules_for_new_passwords_do_not_apply_at_sign_in(
    service: AccountService, database: Database
) -> None:
    account = (await service.register(credentials())).account
    old = SecretStr("aaaaaaaa")
    with pytest.raises(WeakPasswordError) as error:
        check_new_password(EMAIL, old)
    assert {PasswordProblem.TOO_SHORT, PasswordProblem.COMMON} <= set(error.value.problems)
    await store_hash(database, account.id, (await hash_password(old)).get_secret_value())

    signed_in = await service.authenticate(credentials(password=old.get_secret_value()))

    assert signed_in.account == account


async def test_a_hash_that_keeps_changing_ends_the_sign_in_after_a_second_attempt(
    service: AccountService, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = (await service.register(credentials())).account
    hasher = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
    outcomes = after_verification(
        monkeypatch,
        lambda: store_hash(database, account.id, hasher.hash(PASSWORD)),
        times=10,
    )

    with pytest.raises(InvalidCredentialsError):
        await service.authenticate(credentials())

    assert outcomes == [True, True]
    assert await session_count(database) == 1


async def test_unknown_email_and_wrong_password_look_and_cost_the_same(
    service: AccountService, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await service.register(credentials())
    work: list[str] = []
    watch_hashing(monkeypatch, work.append)
    errors: list[InvalidCredentialsError] = []

    for attempt in (credentials("nobody@example.com"), credentials(password=OTHER_PASSWORD)):
        with pytest.raises(InvalidCredentialsError) as error:
            await service.authenticate(attempt)
        errors.append(error.value)

    assert work == ["hash", "verify"]
    assert [str(error) for error in errors] == ["the email address or the password is wrong"] * 2
    assert all(error.__cause__ is None for error in errors)
    assert await session_count(database) == 1


@pytest.mark.parametrize("email", [EMAIL, "nobody@example.com"], ids=["known", "unknown"])
async def test_an_over_long_password_is_just_wrong_at_sign_in(
    service: AccountService, monkeypatch: pytest.MonkeyPatch, email: str
) -> None:
    await service.register(credentials())
    work: list[str] = []
    watch_hashing(monkeypatch, work.append)

    with pytest.raises(InvalidCredentialsError):
        await service.authenticate(credentials(email, "x" * (MAX_PASSWORD_LENGTH + 1)))

    assert work == []


async def test_no_connection_is_held_while_a_password_is_hashed_or_verified(
    service: AccountService, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    held: list[tuple[str, int]] = []
    pool = database.engine.pool

    def record(operation: str) -> None:
        held.append((operation, int(pool.status().split("Checked out connections: ")[1])))

    watch_hashing(monkeypatch, record)
    registered = await service.register(credentials())
    await service.authenticate(credentials())
    await store_outdated_hash(database, registered.account.id)
    await service.authenticate(credentials())
    with pytest.raises(InvalidCredentialsError):
        await service.authenticate(credentials("nobody@example.com"))

    assert held == [(name, 0) for name in ("hash", "verify", "verify", "hash", "hash")]


async def test_a_password_changed_after_verification_opens_no_session(
    service: AccountService, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = (await service.register(credentials())).account
    changed = await hash_password(SecretStr(OTHER_PASSWORD))
    outcomes = after_verification(
        monkeypatch, lambda: change_password(database, account.id, changed)
    )

    with pytest.raises(InvalidCredentialsError):
        await service.authenticate(credentials())

    assert outcomes == [True, False]
    assert await session_count(database) == 0


async def test_a_password_change_in_progress_holds_up_the_sign_in_and_refuses_it(
    service: AccountService, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = (await service.register(credentials())).account
    changed = await hash_password(SecretStr(OTHER_PASSWORD))
    replaced, commit = asyncio.Event(), asyncio.Event()
    changing: list[asyncio.Task[None]] = []

    async def change() -> None:
        async with database.unit_of_work() as session:
            await apply_password_change(session, account.id, changed)
            replaced.set()
            await commit.wait()

    async def start_change() -> None:
        changing.append(asyncio.create_task(change()))
        await replaced.wait()

    after_verification(monkeypatch, start_change)
    signing_in = asyncio.create_task(service.authenticate(credentials()))
    await replaced.wait()
    done, _ = await asyncio.wait({signing_in}, timeout=1)
    assert not done
    commit.set()
    await changing[0]

    with pytest.raises(InvalidCredentialsError):
        await signing_in
    assert await session_count(database) == 0


async def test_a_password_change_waits_for_a_session_being_opened_and_then_ends_it(
    service: AccountService, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = (await service.register(credentials())).account
    changed = await hash_password(SecretStr(OTHER_PASSWORD))
    reached, release = hold_session_creation(monkeypatch)

    signing_in = asyncio.create_task(service.authenticate(credentials()))
    await reached.wait()
    changing = asyncio.create_task(change_password(database, account.id, changed))
    done, _ = await asyncio.wait({changing}, timeout=1)
    assert not done
    release.set()
    signed_in = await signing_in
    await changing

    assert await service.find_session(signed_in.token) is None
    assert await session_count(database) == 0


async def test_an_account_deleted_after_verification_is_like_an_unknown_one(
    service: AccountService, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await service.register(credentials())
    after_verification(monkeypatch, lambda: delete_account(database))

    with pytest.raises(InvalidCredentialsError):
        await service.authenticate(credentials())

    assert await session_count(database) == 0


async def test_a_deletion_during_session_creation_waits_without_a_deadlock(
    service: AccountService, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await service.register(credentials())
    reached, release = hold_session_creation(monkeypatch)

    signing_in = asyncio.create_task(service.authenticate(credentials()))
    await reached.wait()
    deleting = asyncio.create_task(delete_account(database))
    done, _ = await asyncio.wait({deleting}, timeout=1)
    assert not done
    release.set()

    signed_in = await signing_in
    await deleting

    assert await service.find_session(signed_in.token) is None
    assert await account_count(database) == 0


async def test_an_outdated_hash_is_renewed_at_sign_in(
    service: AccountService, database: Database
) -> None:
    account = (await service.register(credentials())).account
    await store_outdated_hash(database, account.id)

    signed_in = await service.authenticate(credentials())

    renewed = await stored_hash(database)
    assert extract_parameters(renewed.get_secret_value()) == profiles.RFC_9106_LOW_MEMORY
    assert not needs_renewal(renewed)
    assert await verify_password(renewed, SecretStr(PASSWORD))
    assert await service.find_session(signed_in.token) is not None


async def test_an_outdated_hash_is_not_renewed_by_a_wrong_password(
    service: AccountService, database: Database
) -> None:
    account = (await service.register(credentials())).account
    weaker = await store_outdated_hash(database, account.id)

    with pytest.raises(InvalidCredentialsError):
        await service.authenticate(credentials(password=OTHER_PASSWORD))

    assert (await stored_hash(database)).get_secret_value() == weaker


async def test_a_hash_renewed_by_another_sign_in_does_not_refuse_this_one(
    service: AccountService, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = (await service.register(credentials())).account
    await store_outdated_hash(database, account.id)
    renewed = await hash_password(SecretStr(PASSWORD))
    outcomes = after_verification(
        monkeypatch, lambda: store_hash(database, account.id, renewed.get_secret_value())
    )

    signed_in = await service.authenticate(credentials())

    assert outcomes == [True, True]
    assert await service.find_session(signed_in.token) is not None
    assert (await stored_hash(database)).get_secret_value() == renewed.get_secret_value()


def no_memory() -> Exception:
    return HashingError("Memory allocation error")


def database_gone() -> Exception:
    return exc.OperationalError("UPDATE", None, Exception("server closed the connection"))


@pytest.mark.parametrize("failure", [no_memory, database_gone], ids=["memory", "database"])
async def test_a_failed_renewal_does_not_undo_the_sign_in(
    service: AccountService,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: Callable[[], Exception],
) -> None:
    account = (await service.register(credentials())).account
    weaker = await store_outdated_hash(database, account.id)

    if failure is no_memory:

        def fail_hashing(operation: str) -> None:
            if operation == "hash":
                raise failure()

        watch_hashing(monkeypatch, fail_hashing)
    else:

        async def fail_renewal(*_: object, **__: object) -> bool:
            raise failure()

        monkeypatch.setattr(accounts, "renew_password_hash", fail_renewal)

    with caplog.at_level(logging.DEBUG):
        signed_in = await service.authenticate(credentials())

    assert await service.find_session(signed_in.token) is not None
    assert (await stored_hash(database)).get_secret_value() == weaker
    assert "was not renewed" in caplog.text
    for secret in (PASSWORD, EMAIL, weaker, signed_in.token.get_secret_value()):
        assert secret not in caplog.text


async def test_an_unexpected_renewal_failure_is_not_ignored(
    service: AccountService, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = (await service.register(credentials())).account
    await store_outdated_hash(database, account.id)

    async def fail_renewal(*_: object, **__: object) -> bool:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(accounts, "renew_password_hash", fail_renewal)

    with pytest.raises(RuntimeError, match="unexpected"):
        await service.authenticate(credentials())


async def test_hashing_that_cannot_run_is_never_a_wrong_password(
    service: AccountService, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Failing(PasswordHasher):
        def hash(self, password: str | bytes, *, salt: bytes | None = None) -> str:
            raise HashingError("Memory allocation error")

        def verify(self, hash: str | bytes, password: str | bytes) -> Literal[True]:
            raise VerificationError("Memory allocation error")

    with monkeypatch.context() as patched:
        patched.setattr(passwords, "_hasher", Failing())
        with pytest.raises(PasswordHashingUnavailableError):
            await service.register(credentials())
    await service.register(credentials())
    monkeypatch.setattr(passwords, "_hasher", Failing())

    for attempt in (
        service.authenticate(credentials()),
        service.authenticate(credentials("nobody@example.com")),
    ):
        with pytest.raises(PasswordHashingUnavailableError):
            await attempt

    assert await account_count(database) == 1
    assert await session_count(database) == 1


async def test_a_damaged_stored_hash_is_an_error_and_opens_no_session(
    service: AccountService, database: Database
) -> None:
    account = (await service.register(credentials())).account
    await store_hash(database, account.id, "$argon2id$damaged")

    with pytest.raises(UnreadablePasswordHashError):
        await service.authenticate(credentials())

    assert await session_count(database) == 1


@pytest.mark.parametrize("operation", ["register", "authenticate"])
async def test_cancelling_during_hashing_writes_nothing(
    service: AccountService, database: Database, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    existing = 0
    if operation == "authenticate":
        await service.register(credentials())
        existing = 1
    started, release = threading.Event(), threading.Event()

    def hold(_: str) -> None:
        started.set()
        release.wait(timeout=10)

    watch_hashing(monkeypatch, hold)
    running = asyncio.create_task(
        service.register(credentials())
        if operation == "register"
        else service.authenticate(credentials())
    )
    assert await asyncio.to_thread(started.wait, 10)

    running.cancel()
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await running
    assert await account_count(database) == existing
    assert await session_count(database) == existing


@pytest.fixture
async def linked(settings: Settings) -> AsyncGenerator[tuple[TcpLink, Database]]:
    async with TcpLink(settings.postgres_host, settings.postgres_port) as link:
        database = Database(
            settings.model_copy(update={"postgres_host": "127.0.0.1", "postgres_port": link.port}),
            TEST_APPLICATION_NAME,
            pool_size=1,
            max_overflow=0,
        )
        yield link, database
        await database.dispose()


async def test_a_database_that_is_away_is_reported_without_secrets(
    linked: tuple[TcpLink, Database],
) -> None:
    link, database = linked
    service = AccountService(database, LIFETIME, open_sign_up=False)
    token = new_session_token().token
    link.cut()

    for attempt in (
        service.register(credentials()),
        service.authenticate(credentials()),
        service.find_session(token),
    ):
        with pytest.raises(DATABASE_UNAVAILABLE) as error:
            await attempt
        shown = "".join(traceback.format_exception(error.value))
        for secret in (PASSWORD, EMAIL, token.get_secret_value()):
            assert secret not in shown


async def test_nothing_secret_shows_in_repr_or_errors(service: AccountService) -> None:
    given = credentials()
    with pytest.raises(WeakPasswordError) as weak:
        await service.register(credentials(password="secretpass"))
    registered = await service.register(given)

    errors: list[BaseException] = [weak.value]
    for attempt in (
        service.register(credentials()),
        service.authenticate(credentials(password=OTHER_PASSWORD)),
    ):
        with pytest.raises(Exception) as error:  # noqa: PT011
            await attempt
        errors.append(error.value)

    shown = (
        repr(given)
        + repr(registered)
        + "".join(repr(error) + "".join(traceback.format_exception(error)) for error in errors)
    )
    for secret in (PASSWORD, EMAIL, registered.token.get_secret_value()):
        assert secret not in shown
