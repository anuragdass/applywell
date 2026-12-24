import asyncio
import hashlib
import hmac
import unicodedata
from concurrent.futures import ThreadPoolExecutor

from argon2 import PasswordHasher, profiles
from argon2.exceptions import (
    HashingError,
    InvalidHashError,
    VerificationError,
    VerifyMismatchError,
)
from pydantic import SecretStr

MAX_PASSWORD_LENGTH = 128
# Composition joins at most four code points, so nothing longer can normalise to an allowed length.
MAX_UNNORMALISED_PASSWORD_LENGTH = 4 * MAX_PASSWORD_LENGTH
MAX_CONCURRENT_HASHES = 2

# argon2-cffi tells these apart from a bad hash by their message only.
_RESOURCE_FAILURES = frozenset({"Memory allocation error", "Threading failure"})

_hasher = PasswordHasher.from_parameters(profiles.RFC_9106_LOW_MEMORY)
# Each hash holds 64 MiB, so this many threads keep hashing within the web container's 384 MiB.
_hashing_threads = ThreadPoolExecutor(MAX_CONCURRENT_HASHES, thread_name_prefix="password-hashing")


class PasswordTooLongError(Exception):
    pass


class UnreadablePasswordHashError(Exception):
    pass


class PasswordHashingUnavailableError(Exception):
    pass


def password_matches(candidate: str, expected: SecretStr) -> bool:
    return hmac.compare_digest(
        hashlib.sha256(candidate.encode()).digest(),
        hashlib.sha256(expected.get_secret_value().encode()).digest(),
    )


def normalised_password(password: SecretStr) -> str:
    text = password.get_secret_value()
    if len(text) <= MAX_UNNORMALISED_PASSWORD_LENGTH:
        text = unicodedata.normalize("NFC", text)
    if len(text) > MAX_PASSWORD_LENGTH:
        raise PasswordTooLongError(f"a password has at most {MAX_PASSWORD_LENGTH} characters")
    return text


def _hashable(password: SecretStr) -> bytes:
    # A strict encoding error would carry the whole password.
    return normalised_password(password).encode(errors="surrogatepass")


async def hash_password(password: SecretStr) -> SecretStr:
    try:
        encoded = await asyncio.get_running_loop().run_in_executor(
            _hashing_threads, _hasher.hash, _hashable(password)
        )
    except HashingError as error:
        raise PasswordHashingUnavailableError("the password could not be hashed") from error
    return SecretStr(encoded)


async def verify_password(password_hash: SecretStr, password: SecretStr) -> bool:
    try:
        await asyncio.get_running_loop().run_in_executor(
            _hashing_threads,
            _hasher.verify,
            password_hash.get_secret_value(),
            _hashable(password),
        )
    except VerifyMismatchError:
        return False
    except InvalidHashError, UnicodeEncodeError:
        raise UnreadablePasswordHashError("the stored password hash is not readable") from None
    except VerificationError as error:
        if str(error) in _RESOURCE_FAILURES:
            raise PasswordHashingUnavailableError("the password could not be checked") from error
        raise UnreadablePasswordHashError("the stored password hash is not readable") from error
    return True


async def spend_verification_time(password: SecretStr) -> None:
    await hash_password(password)


def needs_renewal(password_hash: SecretStr) -> bool:
    try:
        return _hasher.check_needs_rehash(password_hash.get_secret_value())
    except InvalidHashError:
        raise UnreadablePasswordHashError("the stored password hash is not readable") from None
