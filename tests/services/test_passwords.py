import asyncio
import threading
import unicodedata
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Literal

import pytest
from argon2 import PasswordHasher, Type, extract_parameters, profiles
from argon2.exceptions import HashingError, VerificationError
from argon2.low_level import error_to_str
from pydantic import SecretStr

from applywell.services import passwords
from applywell.services.passwords import (
    MAX_PASSWORD_LENGTH,
    MAX_UNNORMALISED_PASSWORD_LENGTH,
    PasswordHashingUnavailableError,
    PasswordTooLongError,
    UnreadablePasswordHashError,
    hash_password,
    needs_renewal,
    spend_verification_time,
    verify_password,
)

PASSWORD = SecretStr("correct horse battery staple")
TOO_LONG = SecretStr("x" * (MAX_PASSWORD_LENGTH + 1))
HASHING_MEMORY_BUDGET = 128 * 1024 * 1024


async def test_a_password_is_hashed_with_the_recommended_argon2id_profile() -> None:
    password_hash = await hash_password(PASSWORD)

    assert extract_parameters(password_hash.get_secret_value()) == profiles.RFC_9106_LOW_MEMORY
    assert extract_parameters(password_hash.get_secret_value()).type is Type.ID
    assert PASSWORD.get_secret_value() not in password_hash.get_secret_value()
    assert password_hash.get_secret_value() not in repr(password_hash)
    assert not needs_renewal(password_hash)


async def test_only_the_same_password_is_verified() -> None:
    password_hash = await hash_password(PASSWORD)

    assert await verify_password(password_hash, PASSWORD)
    assert not await verify_password(password_hash, SecretStr("correct horse battery stapl"))
    assert (await hash_password(PASSWORD)).get_secret_value() != password_hash.get_secret_value()


async def test_the_longest_allowed_password_is_accepted() -> None:
    longest = SecretStr("é" * MAX_PASSWORD_LENGTH)

    assert await verify_password(await hash_password(longest), longest)


async def test_composed_and_decomposed_forms_of_a_password_match() -> None:
    composed, decomposed = SecretStr("caf\u00e9 password"), SecretStr("cafe\u0301 password")

    assert await verify_password(await hash_password(composed), decomposed)
    assert await verify_password(await hash_password(decomposed), composed)


async def test_a_full_width_letter_and_its_ascii_form_are_different_passwords() -> None:
    password_hash = await hash_password(SecretStr("\uff50assword"))

    assert not await verify_password(password_hash, SecretStr("password"))


@pytest.mark.parametrize(
    "password",
    [
        unicodedata.normalize("NFD", "\u1f82" * MAX_PASSWORD_LENGTH),
        "\U0001d160" * 42 + "ab",
    ],
    ids=["most decomposed", "expanding"],
)
async def test_the_length_limit_counts_the_normalised_text(password: str) -> None:
    await hash_password(SecretStr(password))


@pytest.mark.parametrize(
    "password",
    ["e\u0301" * (MAX_PASSWORD_LENGTH + 1), "\U0001d160" * 43],
    ids=["decomposed", "expanding past the limit"],
)
async def test_a_password_too_long_once_normalised_is_refused(password: str) -> None:
    with pytest.raises(PasswordTooLongError):
        await hash_password(SecretStr(password))


async def test_a_huge_password_is_refused_without_being_normalised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(form: str, text: str) -> str:
        raise AssertionError("normalised")

    monkeypatch.setattr(passwords, "unicodedata", SimpleNamespace(normalize=refuse))

    with pytest.raises(PasswordTooLongError):
        await hash_password(SecretStr("x" * (MAX_UNNORMALISED_PASSWORD_LENGTH + 1)))


async def test_text_that_is_not_valid_unicode_is_hashed_without_an_error() -> None:
    odd = SecretStr("password\ud800")

    assert await verify_password(await hash_password(odd), odd)


async def test_a_longer_password_is_refused_everywhere_it_would_be_hashed() -> None:
    password_hash = await hash_password(PASSWORD)

    for attempt in (
        hash_password(TOO_LONG),
        verify_password(password_hash, TOO_LONG),
        spend_verification_time(TOO_LONG),
    ):
        with pytest.raises(PasswordTooLongError) as error:
            await attempt
        assert TOO_LONG.get_secret_value() not in str(error.value)


@pytest.mark.parametrize(
    "stored",
    [
        "",
        "not a hash",
        "$2b$12$R9h/cIPz0gi.URNNX3kh2OPST9/PgBkqquzi.Ss7KIUgO2t0jWMUW",
        "$argon2id$garbage",
        "$argon2id$v=19$m=65536,t=3,p=4$é$digest",
    ],
)
async def test_an_unreadable_stored_hash_is_an_error_and_not_a_mismatch(stored: str) -> None:
    with pytest.raises(UnreadablePasswordHashError) as verification:
        await verify_password(SecretStr(stored), PASSWORD)

    assert not stored or stored not in str(verification.value)


@pytest.mark.parametrize("stored", ["", "not a hash", "$argon2id$garbage"])
def test_renewal_of_an_unreadable_hash_is_an_error(stored: str) -> None:
    with pytest.raises(UnreadablePasswordHashError):
        needs_renewal(SecretStr(stored))


def test_a_hash_with_weaker_parameters_needs_renewal() -> None:
    weaker = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)

    assert needs_renewal(SecretStr(weaker.hash("password")))


async def test_spending_verification_time_costs_one_hash(monkeypatch: pytest.MonkeyPatch) -> None:
    hashed: list[str | bytes] = []

    class Recording(PasswordHasher):
        def hash(self, password: str | bytes, *, salt: bytes | None = None) -> str:
            hashed.append(password)
            return super().hash(password, salt=salt)

    monkeypatch.setattr(passwords, "_hasher", Recording.from_parameters(profiles.CHEAPEST))

    await spend_verification_time(PASSWORD)

    assert hashed == [PASSWORD.get_secret_value().encode()]


async def hash_one() -> object:
    return await hash_password(PASSWORD)


async def verify_one() -> object:
    return await verify_password(SecretStr("stored"), PASSWORD)


@pytest.mark.parametrize(
    "operations",
    [(hash_one,), (verify_one,), (hash_one, verify_one)],
    ids=["hashing", "verifying", "both"],
)
async def test_hashing_stays_within_its_memory_budget_and_off_the_event_loop(
    monkeypatch: pytest.MonkeyPatch, operations: tuple[Callable[[], Awaitable[object]], ...]
) -> None:
    release = threading.Event()
    started: list[str] = []

    def hold() -> None:
        started.append(threading.current_thread().name)
        release.wait(timeout=10)

    class Held(PasswordHasher):
        def hash(self, password: str | bytes, *, salt: bytes | None = None) -> str:
            hold()
            return "held"

        def verify(self, hash: str | bytes, password: str | bytes) -> Literal[True]:
            hold()
            return True

    monkeypatch.setattr(passwords, "_hasher", Held())
    waiting = [asyncio.ensure_future(operation()) for operation in operations * 6]
    await asyncio.sleep(0.2)
    running = len(started)
    waiting[0].cancel()
    await asyncio.sleep(0.2)
    running_after_a_cancellation = len(started)
    release.set()
    await asyncio.gather(*waiting, return_exceptions=True)

    held_bytes = running * profiles.RFC_9106_LOW_MEMORY.memory_cost * 1024
    assert 0 < held_bytes <= HASHING_MEMORY_BUDGET
    assert running_after_a_cancellation == running
    assert threading.current_thread().name not in started


@pytest.mark.parametrize("code", [-22, -33], ids=["memory", "threads"])
async def test_hashing_that_cannot_run_is_not_reported_as_a_damaged_hash(
    monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    class Failing(PasswordHasher):
        def hash(self, password: str | bytes, *, salt: bytes | None = None) -> str:
            raise HashingError(error_to_str(code))

        def verify(self, hash: str | bytes, password: str | bytes) -> Literal[True]:
            raise VerificationError(error_to_str(code))

    monkeypatch.setattr(passwords, "_hasher", Failing())

    for attempt in (hash_one(), verify_one(), spend_verification_time(PASSWORD)):
        with pytest.raises(PasswordHashingUnavailableError):
            await attempt
