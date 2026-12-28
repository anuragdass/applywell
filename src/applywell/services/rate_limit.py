import asyncio
import contextlib
import hashlib
import secrets
import time
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address, ip_address
from uuid import UUID

from itsdangerous import Signer
from pydantic import NonNegativeInt, TypeAdapter
from redis.asyncio import Redis
from redis.exceptions import RedisError

from applywell.config import Settings

KEY_PREFIX = "applywell:limit:"
IPV6_HOST_BITS = 64
UNKNOWN_CLIENT = "unknown"

# One script, so that no other request can be counted between the check and the count.
COUNT_ATTEMPT = """
local now, member = tonumber(ARGV[1]), ARGV[2]
local wait = 0
for position, key in ipairs(KEYS) do
  local limit = tonumber(ARGV[2 * position + 1])
  local window = tonumber(ARGV[2 * position + 2])
  redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window)
  local excess = redis.call('ZCARD', key) - limit
  if excess >= 0 then
    local frees_a_place = redis.call('ZRANGE', key, excess, excess, 'WITHSCORES')
    wait = math.max(wait, tonumber(frees_a_place[2]) + window - now)
  end
end
if wait > 0 then
  return wait
end
for position, key in ipairs(KEYS) do
  redis.call('ZADD', key, now, member)
  redis.call('PEXPIRE', key, ARGV[2 * position + 2])
end
return 0
"""

_WAIT_MILLISECONDS = TypeAdapter(NonNegativeInt)


class TooManyAttemptsError(Exception):
    def __init__(self, retry_after_seconds: float) -> None:
        super().__init__("too many attempts")
        self.retry_after_seconds = retry_after_seconds


class AttemptLimitsUnavailableError(Exception):
    pass


@dataclass(frozen=True)
class Attempt:
    member: str
    own_key: str
    shared_keys: tuple[str, ...]


@dataclass(frozen=True)
class _Limit:
    key: str
    max_attempts: int
    window_seconds: int


def client_network(host: str | None) -> str:
    if host is None:
        return UNKNOWN_CLIENT
    try:
        address = ip_address(host)
    except ValueError:
        return host
    if isinstance(address, IPv4Address):
        return str(address)
    if address.ipv4_mapped:
        return str(address.ipv4_mapped)
    return str(IPv6Address(int(address) >> IPV6_HOST_BITS << IPV6_HOST_BITS))


class AttemptLimits:
    def __init__(
        self, redis: Redis, settings: Settings, clock: Callable[[], float] = time.time
    ) -> None:
        self._redis = redis
        self._settings = settings
        self._clock = clock
        self._count = redis.register_script(COUNT_ATTEMPT)
        self._signer = Signer(
            settings.secret_key.get_secret_value(),
            salt="attempt-limits",
            key_derivation="hmac",
            digest_method=hashlib.sha256,
        )

    async def count_sign_in(
        self, email: str, host: str | None, *, known_device: str | None = None
    ) -> Attempt:
        """A device that signed in before has a count of its own in place of the account's.

        Strangers who use up the account's attempts would otherwise lock its owner out.
        """
        network = client_network(host)
        settings = self._settings
        own = _Limit(
            self._key("sign-in:account-address", email, network),
            settings.login_max_attempts,
            settings.login_window_seconds,
        )
        account = (
            _Limit(
                self._key("sign-in:account", email),
                settings.login_account_max_attempts,
                settings.login_account_window_seconds,
            )
            if known_device is None
            else _Limit(
                self._key("sign-in:device", email, known_device),
                settings.login_max_attempts,
                settings.login_window_seconds,
            )
        )
        address = _Limit(
            self._key("sign-in:address", network),
            settings.login_address_max_attempts,
            settings.login_address_window_seconds,
        )
        member = await self._acquire(own, account, address)
        return Attempt(member, own.key, (account.key, address.key))

    async def count_sign_up(self, host: str | None) -> None:
        await self._acquire(
            _Limit(
                self._key("sign-up:address", client_network(host)),
                self._settings.sign_up_max_attempts,
                self._settings.sign_up_window_seconds,
            )
        )

    async def count_account_email(self, email: str, host: str | None) -> None:
        """Counted for every address alike, so that a refusal does not say which has an account."""
        window = self._settings.account_email_window_seconds
        await self._acquire(
            _Limit(
                self._key("account-email:account", email),
                self._settings.account_email_max_requests,
                window,
            ),
            _Limit(
                self._key("account-email:address", client_network(host)),
                self._settings.account_email_address_max_requests,
                window,
            ),
        )

    async def count_resume_reading(self, account_id: UUID) -> None:
        """An upload and a request to read again: each can cost a reading by the model."""
        await self._acquire(
            _Limit(
                self._key("resume-reading:account", str(account_id)),
                self._settings.resume_upload_max_attempts,
                self._settings.resume_upload_window_seconds,
            )
        )

    async def count_password_change(self, account_id: UUID) -> Attempt:
        own = _Limit(
            self._key("password-change:account", str(account_id)),
            self._settings.password_change_max_attempts,
            self._settings.password_change_window_seconds,
        )
        return Attempt(await self._acquire(own), own.key, ())

    async def count_test_alert(self, account_id: UUID) -> None:
        await self._acquire(
            _Limit(
                self._key("test-alert:account", str(account_id)),
                self._settings.push_test_max_attempts,
                self._settings.push_test_window_seconds,
            )
        )

    async def forgive(self, attempt: Attempt) -> None:
        await self._release(attempt, clearing_own_count=True)

    async def withdraw(self, attempt: Attempt) -> None:
        await self._release(attempt, clearing_own_count=False)

    async def _release(self, attempt: Attempt, *, clearing_own_count: bool) -> None:
        async with self._reaching_redis(), self._redis.pipeline(transaction=True) as pipeline:
            if clearing_own_count:
                pipeline.delete(attempt.own_key)
            else:
                pipeline.zrem(attempt.own_key, attempt.member)
            for key in attempt.shared_keys:
                pipeline.zrem(key, attempt.member)
            await pipeline.execute()

    async def _acquire(self, *limits: _Limit) -> str:
        member = secrets.token_hex(16)
        arguments: list[int | str] = [int(self._clock() * 1000), member]
        for limit in limits:
            arguments += [limit.max_attempts, limit.window_seconds * 1000]
        async with self._reaching_redis():
            reply: object = await self._count(keys=[limit.key for limit in limits], args=arguments)
        if wait := _WAIT_MILLISECONDS.validate_python(reply):
            raise TooManyAttemptsError(wait / 1000)
        return member

    @contextlib.asynccontextmanager
    async def _reaching_redis(self) -> AsyncGenerator[None]:
        try:
            async with asyncio.timeout(self._settings.redis_timeout_seconds):
                yield
        except (RedisError, TimeoutError) as error:
            raise AttemptLimitsUnavailableError(type(error).__name__) from error

    def _key(self, kind: str, *subject: str) -> str:
        digest = self._signer.get_signature("\0".join(subject)).decode()
        return f"{KEY_PREFIX}{kind}:{digest}"
