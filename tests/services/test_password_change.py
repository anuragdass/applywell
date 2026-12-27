import asyncio
import logging
import threading
import traceback
from collections.abc import Callable, Coroutine
from datetime import timedelta
from uuid import UUID

import pytest
from argon2 import PasswordHasher
from argon2.exceptions import HashingError
from pydantic import SecretStr
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.account_sessions import delete_expired_sessions, end_account_sessions
from applywell.db.accounts import lock_out_sign_ins, replace_password_hash
from applywell.db.connection import Database
from applywell.db.models import AccountSessionRecord
from applywell.schemas.accounts import LiveSession, PasswordProblem, SignedIn
from applywell.services import accounts
from applywell.services.accounts import (
    AccountService,
    InvalidCredentialsError,
    SessionEndedError,
    UnchangedPasswordError,
    WrongCurrentPasswordError,
)
from applywell.services.password_rules import WeakPasswordError
from applywell.services.passwords import (
    MAX_PASSWORD_LENGTH,
    PasswordHashingUnavailableError,
    hash_password,
    verify_password,
)
from tests.account_steps import (
    EMAIL,
    LIFETIME,
    OTHER_PASSWORD,
    PASSWORD,
    after_verification,
    credentials,
    delete_account,
    hold_session_creation,
    session_count,
    store_hash,
    store_outdated_hash,
    stored_hash,
    wait_for,
    watch_held_connections,
)
from tests.conftest import eventually, is_blocked_on_a_lock
from tests.hashing import watch_hashing

NEW_PASSWORD = "seven lanterns over the harbour"
SECOND_NEW_PASSWORD = "quiet violins beside the orchard"


@pytest.fixture
def service(database: Database) -> AccountService:
    return AccountService(database, LIFETIME, open_sign_up=True)


@pytest.fixture
async def mine(service: AccountService) -> SignedIn:
    return await service.register(credentials())


def live(signed_in: SignedIn) -> LiveSession:
    return LiveSession(account=signed_in.account, session=signed_in.session)


async def is_live(service: AccountService, signed_in: SignedIn) -> bool:
    return await service.find_session(signed_in.token) is not None


async def change(
    service: AccountService,
    signed_in: SignedIn,
    current: str = PASSWORD,
    new: str = NEW_PASSWORD,
) -> None:
    await service.change_password(live(signed_in), SecretStr(current), SecretStr(new), browser=None)


async def has_password(database: Database, account_id: UUID, password: str) -> bool:
    return await verify_password(await stored_hash(database, account_id), SecretStr(password))


def hold_after[**Given, Result](
    monkeypatch: pytest.MonkeyPatch, step: Callable[Given, Coroutine[None, None, Result]]
) -> tuple[asyncio.Event, asyncio.Event]:
    reached, release = asyncio.Event(), asyncio.Event()

    async def held(*args: Given.args, **kwargs: Given.kwargs) -> Result:
        result = await step(*args, **kwargs)
        reached.set()
        await release.wait()
        return result

    monkeypatch.setattr(accounts, step.__name__, held)
    return reached, release


async def expire(database: Database, signed_in: SignedIn) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            update(AccountSessionRecord)
            .where(AccountSessionRecord.id == signed_in.session.id)
            .values(expires_at=signed_in.session.created_at - timedelta(seconds=1))
        )


async def test_a_change_locks_out_the_old_password_and_every_other_session(
    service: AccountService, mine: SignedIn, database: Database
) -> None:
    others = [await service.authenticate(credentials()) for _ in range(2)]
    stranger = await service.register(credentials("other@example.com"))

    await change(service, mine)

    assert await is_live(service, mine)
    assert not any([await is_live(service, other) for other in others])
    assert await is_live(service, stranger)
    with pytest.raises(InvalidCredentialsError):
        await service.authenticate(credentials())
    await service.authenticate(credentials(password=NEW_PASSWORD))
    await service.authenticate(credentials("other@example.com"))


@pytest.mark.parametrize(
    "current", [OTHER_PASSWORD, "", "x" * (MAX_PASSWORD_LENGTH + 1)], ids=["wrong", "none", "long"]
)
async def test_a_wrong_current_password_changes_nothing(
    service: AccountService, mine: SignedIn, database: Database, current: str
) -> None:
    other = await service.authenticate(credentials())
    before = await stored_hash(database, mine.account.id)

    with pytest.raises(WrongCurrentPasswordError):
        await change(service, mine, current)

    assert await stored_hash(database, mine.account.id) == before
    assert await is_live(service, mine)
    assert await is_live(service, other)


@pytest.mark.parametrize(
    "refused",
    [
        ("short", PasswordProblem.TOO_SHORT),
        ("x" * (MAX_PASSWORD_LENGTH + 1), PasswordProblem.TOO_LONG),
        ("password1234", PasswordProblem.COMMON),
        ("person12345!", PasswordProblem.MATCHES_EMAIL),
    ],
)
async def test_a_refused_new_password_changes_nothing_and_costs_no_hash(
    service: AccountService,
    mine: SignedIn,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    refused: tuple[str, PasswordProblem],
) -> None:
    new, problem = refused
    other = await service.authenticate(credentials())
    before = await stored_hash(database, mine.account.id)
    work: list[str] = []
    watch_hashing(monkeypatch, work.append)

    with pytest.raises(WeakPasswordError) as error:
        await change(service, mine, new=new)

    assert problem in error.value.problems
    assert work == []
    assert await stored_hash(database, mine.account.id) == before
    assert await is_live(service, other)


@pytest.mark.parametrize("new", [PASSWORD, "plum cafe\u0301 orbit seventeen"])
async def test_the_current_password_is_not_a_new_one(
    service: AccountService, mine: SignedIn, database: Database, new: str
) -> None:
    other = await service.authenticate(credentials())
    before = await stored_hash(database, mine.account.id)

    with pytest.raises(UnchangedPasswordError):
        await change(service, mine, new=new)

    assert await stored_hash(database, mine.account.id) == before
    assert await is_live(service, other)


async def test_a_form_sent_twice_finds_its_own_change(
    service: AccountService, mine: SignedIn, database: Database
) -> None:
    await change(service, mine)
    changed = await stored_hash(database, mine.account.id)

    with pytest.raises(UnchangedPasswordError):
        await change(service, mine)

    assert await stored_hash(database, mine.account.id) == changed


async def test_hashing_that_cannot_run_changes_nothing(
    service: AccountService, mine: SignedIn, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = await service.authenticate(credentials())
    before = await stored_hash(database, mine.account.id)

    def fail_hashing(operation: str) -> None:
        if operation == "hash":
            raise HashingError("Memory allocation error")

    watch_hashing(monkeypatch, fail_hashing)

    with pytest.raises(PasswordHashingUnavailableError):
        await change(service, mine)

    assert await stored_hash(database, mine.account.id) == before
    assert await is_live(service, other)


async def end_own(service: AccountService, database: Database, signed_in: SignedIn) -> None:
    await service.end_session(signed_in.session.id, None)


async def expire_own(service: AccountService, database: Database, signed_in: SignedIn) -> None:
    await expire(database, signed_in)


async def delete_own(service: AccountService, database: Database, signed_in: SignedIn) -> None:
    await delete_account(database)


type Loss = Callable[[AccountService, Database, SignedIn], Coroutine[None, None, None]]
LOSSES: list[Loss] = [end_own, expire_own, delete_own]


@pytest.mark.parametrize("lose", LOSSES)
async def test_a_session_that_is_gone_can_change_nothing_and_test_no_password(
    service: AccountService,
    mine: SignedIn,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    lose: Loss,
) -> None:
    other = await service.authenticate(credentials())
    await lose(service, database, mine)
    remaining = await session_count(database)
    work: list[str] = []
    watch_hashing(monkeypatch, work.append)

    for current in (PASSWORD, OTHER_PASSWORD):
        with pytest.raises(SessionEndedError):
            await change(service, mine, current)
    with pytest.raises(SessionEndedError):
        await service.end_other_sessions(live(mine), browser=None)

    assert work == []
    assert await session_count(database) == remaining
    assert await is_live(service, other) is (lose is not delete_own)


@pytest.mark.parametrize("lose", LOSSES)
async def test_a_session_lost_after_verification_changes_nothing(
    service: AccountService,
    mine: SignedIn,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    lose: Loss,
) -> None:
    other = await service.authenticate(credentials())
    after_verification(monkeypatch, lambda: lose(service, database, mine))

    with pytest.raises(SessionEndedError):
        await change(service, mine)

    if lose is not delete_own:
        assert await has_password(database, mine.account.id, PASSWORD)
        assert await is_live(service, other)


@pytest.mark.parametrize("same_session", [False, True], ids=["two sessions", "one session"])
async def test_of_two_changes_at_once_exactly_one_wins(
    service: AccountService,
    mine: SignedIn,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    same_session: bool,
) -> None:
    theirs = mine if same_session else await service.authenticate(credentials())
    both_verified = asyncio.Event()
    verified: list[None] = []

    async def wait_for_the_other() -> None:
        verified.append(None)
        if len(verified) == 2:
            both_verified.set()
        await wait_for(both_verified)

    after_verification(monkeypatch, wait_for_the_other, times=2)

    outcomes = await asyncio.gather(
        change(service, mine, new=NEW_PASSWORD),
        change(service, theirs, new=SECOND_NEW_PASSWORD),
        return_exceptions=True,
    )

    loser_error = WrongCurrentPasswordError if same_session else SessionEndedError
    assert sorted(type(outcome).__name__ for outcome in outcomes) == sorted(
        ["NoneType", loser_error.__name__]
    )
    winner = outcomes.index(None)
    won, lost = (NEW_PASSWORD, SECOND_NEW_PASSWORD)[:: -1 if winner else 1]
    assert await has_password(database, mine.account.id, won)
    assert not await has_password(database, mine.account.id, lost)
    assert await is_live(service, (mine, theirs)[winner])
    assert await session_count(database) == 1


async def test_a_hash_renewed_after_verification_does_not_stop_the_change(
    service: AccountService, mine: SignedIn, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    renewed = await hash_password(SecretStr(PASSWORD))
    outcomes = after_verification(
        monkeypatch,
        lambda: store_hash(database, mine.account.id, renewed.get_secret_value()),
    )

    await change(service, mine)

    assert outcomes == [True, True]
    assert await has_password(database, mine.account.id, NEW_PASSWORD)


async def test_a_change_waits_for_a_renewal_in_progress_and_then_applies(
    service: AccountService, mine: SignedIn, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await store_outdated_hash(database, mine.account.id)
    renewed, release = asyncio.Event(), asyncio.Event()

    async def replace_and_hold_the_first(
        session: AsyncSession, account_id: UUID, *, verified_hash: SecretStr, new_hash: SecretStr
    ) -> bool:
        first = not renewed.is_set()
        replaced = await replace_password_hash(
            session, account_id, verified_hash=verified_hash, new_hash=new_hash
        )
        if first:
            renewed.set()
            await release.wait()
        return replaced

    monkeypatch.setattr(accounts, "replace_password_hash", replace_and_hold_the_first)
    signing_in = asyncio.create_task(service.authenticate(credentials()))
    await wait_for(renewed)
    changing = asyncio.create_task(change(service, mine))
    await eventually(lambda: is_blocked_on_a_lock(database))
    release.set()
    signed_in = await signing_in
    await changing

    assert await has_password(database, mine.account.id, NEW_PASSWORD)
    assert not await is_live(service, signed_in)
    assert await is_live(service, mine)


async def test_a_hash_that_keeps_changing_ends_the_change(
    service: AccountService, mine: SignedIn, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    hasher = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
    outcomes = after_verification(
        monkeypatch,
        lambda: store_hash(database, mine.account.id, hasher.hash(PASSWORD)),
        times=10,
    )

    with pytest.raises(WrongCurrentPasswordError):
        await change(service, mine)

    assert outcomes == [True, True]
    assert await has_password(database, mine.account.id, PASSWORD)


async def test_no_connection_is_held_while_a_change_verifies_or_hashes(
    service: AccountService, mine: SignedIn, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    renewed = await hash_password(SecretStr(PASSWORD))
    held = watch_held_connections(monkeypatch, database)
    after_verification(
        monkeypatch,
        lambda: store_hash(database, mine.account.id, renewed.get_secret_value()),
    )

    await change(service, mine)

    assert held == [(name, 0) for name in ("verify", "hash", "verify", "hash")]


@pytest.mark.parametrize("during", ["verify", "hash"])
async def test_cancelling_a_change_writes_nothing(
    service: AccountService,
    mine: SignedIn,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    during: str,
) -> None:
    other = await service.authenticate(credentials())
    before = await stored_hash(database, mine.account.id)
    started, release = threading.Event(), threading.Event()

    def hold(operation: str) -> None:
        if operation == during:
            started.set()
            release.wait(timeout=10)

    watch_hashing(monkeypatch, hold)
    changing = asyncio.create_task(change(service, mine))
    assert await asyncio.to_thread(started.wait, 10)

    changing.cancel()
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await changing
    assert await stored_hash(database, mine.account.id) == before
    assert await is_live(service, other)


async def end_others(service: AccountService, signed_in: SignedIn) -> None:
    await service.end_other_sessions(live(signed_in), browser=None)


type Lockout = Callable[[AccountService, SignedIn], Coroutine[None, None, None]]
LOCKOUTS: list[Lockout] = [change, end_others]


@pytest.mark.parametrize("lock_out", LOCKOUTS)
async def test_a_sign_in_that_is_opening_its_session_does_not_keep_it(
    service: AccountService,
    mine: SignedIn,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    lock_out: Lockout,
) -> None:
    reached, release = hold_session_creation(monkeypatch)
    signing_in = asyncio.create_task(service.authenticate(credentials()))
    await wait_for(reached)

    locking_out = asyncio.create_task(lock_out(service, mine))
    await eventually(lambda: is_blocked_on_a_lock(database))
    release.set()
    signed_in = await signing_in
    await locking_out

    assert not await is_live(service, signed_in)
    assert await is_live(service, mine)
    assert await session_count(database) == 1


async def test_a_sign_in_with_the_old_password_waits_for_the_change_and_is_refused(
    service: AccountService, mine: SignedIn, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    reached, release = hold_after(monkeypatch, end_account_sessions)
    changing = asyncio.create_task(change(service, mine))
    await wait_for(reached)

    signing_in = asyncio.create_task(service.authenticate(credentials()))
    await eventually(lambda: is_blocked_on_a_lock(database))
    release.set()
    await changing

    with pytest.raises(InvalidCredentialsError):
        await signing_in
    assert await session_count(database) == 1


async def delete_during(
    database: Database, locking_out: asyncio.Task[None], held: tuple[asyncio.Event, asyncio.Event]
) -> None:
    reached, release = held
    await wait_for(reached)
    deleting = asyncio.create_task(delete_account(database))
    await eventually(lambda: is_blocked_on_a_lock(database))
    release.set()
    await locking_out
    await deleting


async def test_a_deletion_waits_for_a_change_that_has_only_replaced_the_hash(
    service: AccountService, mine: SignedIn, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await service.authenticate(credentials())
    held = hold_after(monkeypatch, replace_password_hash)

    await delete_during(database, asyncio.create_task(change(service, mine)), held)

    assert await session_count(database) == 0


async def test_a_deletion_waits_for_an_ending_of_sessions_that_has_only_taken_its_locks(
    service: AccountService, mine: SignedIn, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    await service.authenticate(credentials())
    held = hold_after(monkeypatch, lock_out_sign_ins)

    await delete_during(database, asyncio.create_task(end_others(service, mine)), held)

    assert await session_count(database) == 0


@pytest.mark.parametrize("lock_out", LOCKOUTS)
async def test_a_lockout_waits_for_a_deletion_in_progress_and_finds_nothing(
    service: AccountService,
    mine: SignedIn,
    database: Database,
    lock_out: Lockout,
) -> None:
    async with database.unit_of_work() as session:
        await session.execute(text("DELETE FROM accounts"))
        locking_out = asyncio.create_task(lock_out(service, mine))
        await eventually(lambda: is_blocked_on_a_lock(database))

    with pytest.raises(SessionEndedError):
        await locking_out


@pytest.mark.parametrize("lock_out", LOCKOUTS)
async def test_the_cleanup_does_not_wait_for_a_lockout_and_neither_fails(
    service: AccountService,
    mine: SignedIn,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    lock_out: Lockout,
) -> None:
    other = await service.authenticate(credentials())
    stale = await service.authenticate(credentials())
    await expire(database, stale)
    reached, release = hold_after(monkeypatch, end_account_sessions)
    locking_out = asyncio.create_task(lock_out(service, mine))
    await wait_for(reached)

    async with asyncio.timeout(5), database.unit_of_work() as session:
        await delete_expired_sessions(session)
    release.set()
    await locking_out

    assert not await is_live(service, other)
    assert await session_count(database) == 1


async def test_ending_other_sessions_keeps_this_one_the_password_and_other_accounts(
    service: AccountService, mine: SignedIn, database: Database
) -> None:
    other = await service.authenticate(credentials())
    stranger = await service.register(credentials("other@example.com"))
    before = await stored_hash(database, mine.account.id)

    await service.end_other_sessions(live(mine), browser=None)

    assert await is_live(service, mine)
    assert not await is_live(service, other)
    assert await is_live(service, stranger)
    assert await stored_hash(database, mine.account.id) == before


async def test_of_two_sessions_ending_each_other_at_once_one_survives(
    service: AccountService, mine: SignedIn, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    theirs = await service.authenticate(credentials())
    reached, release = hold_after(monkeypatch, end_account_sessions)
    first = asyncio.create_task(end_others(service, mine))
    await wait_for(reached)

    second = asyncio.create_task(end_others(service, theirs))
    await eventually(lambda: is_blocked_on_a_lock(database))
    release.set()
    await first

    with pytest.raises(SessionEndedError):
        await second
    assert await is_live(service, mine)
    assert not await is_live(service, theirs)


async def test_no_secret_shows_in_errors_or_logs(
    service: AccountService, mine: SignedIn, database: Database, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    before = (await stored_hash(database, mine.account.id)).get_secret_value()
    errors: list[Exception] = []
    for current, new in ((OTHER_PASSWORD, NEW_PASSWORD), (PASSWORD, PASSWORD), (PASSWORD, "short")):
        with pytest.raises(Exception) as error:  # noqa: PT011
            await change(service, mine, current, new)
        errors.append(error.value)
    await change(service, mine)
    await service.end_session(mine.session.id, None)
    with pytest.raises(SessionEndedError) as ended:
        await change(service, mine)
    errors.append(ended.value)

    shown = caplog.text + "".join("".join(traceback.format_exception(error)) for error in errors)
    after = (await stored_hash(database, mine.account.id)).get_secret_value()
    for secret in (
        PASSWORD,
        OTHER_PASSWORD,
        NEW_PASSWORD,
        EMAIL,
        before,
        after,
        mine.token.get_secret_value(),
    ):
        assert secret not in shown
