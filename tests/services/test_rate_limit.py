import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from redis.asyncio import Redis

from applywell.clients.redis_client import create_redis
from applywell.config import Settings
from applywell.services import rate_limit
from applywell.services.rate_limit import (
    Attempt,
    AttemptLimits,
    AttemptLimitsUnavailableError,
    TooManyAttemptsError,
    client_network,
)
from tests.tcp_link import TcpLink

EMAIL = "person@example.com"
HOME = "192.0.2.1"
ELSEWHERE = "198.51.100.7"


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def limited(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "login_max_attempts": 2,
            "login_window_seconds": 60,
            "login_account_max_attempts": 4,
            "login_account_window_seconds": 600,
            "login_address_max_attempts": 5,
            "login_address_window_seconds": 60,
            "sign_up_max_attempts": 2,
            "sign_up_window_seconds": 60,
            "password_change_max_attempts": 2,
            "password_change_window_seconds": 120,
        }
    )


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
async def redis(settings: Settings) -> AsyncGenerator[Redis]:
    client = create_redis(settings, "applywell-tests")
    yield client
    await client.aclose()


@pytest.fixture
def limits(redis: Redis, limited: Settings, clock: Clock) -> AttemptLimits:
    return AttemptLimits(redis, limited, clock)


async def refused_for(counting: Awaitable[object]) -> float:
    with pytest.raises(TooManyAttemptsError) as refusal:
        await counting
    return refusal.value.retry_after_seconds


async def test_an_account_is_limited_from_one_address_until_the_window_ends(
    limits: AttemptLimits, clock: Clock
) -> None:
    await limits.count_sign_in(EMAIL, HOME)
    clock.now += 10
    await limits.count_sign_in(EMAIL, HOME)

    assert await refused_for(limits.count_sign_in(EMAIL, HOME)) == 50
    clock.now += 49.999
    assert await refused_for(limits.count_sign_in(EMAIL, HOME)) == pytest.approx(0.001)
    clock.now += 0.001
    await limits.count_sign_in(EMAIL, HOME)


async def test_an_account_is_limited_over_all_addresses_without_locking_out_at_once(
    limits: AttemptLimits,
) -> None:
    for _ in range(2):
        await limits.count_sign_in(EMAIL, ELSEWHERE)
    await refused_for(limits.count_sign_in(EMAIL, ELSEWHERE))
    owner = await limits.count_sign_in(EMAIL, HOME)
    await limits.forgive(owner)
    for _ in range(2):
        await limits.count_sign_in(EMAIL, "203.0.113.9")

    assert await refused_for(limits.count_sign_in(EMAIL, HOME)) == 600


async def test_strangers_cannot_use_up_the_attempts_of_a_known_device(
    limits: AttemptLimits,
) -> None:
    for address in (ELSEWHERE, ELSEWHERE, "203.0.113.9", "203.0.113.9"):
        await limits.count_sign_in(EMAIL, address)
    await refused_for(limits.count_sign_in(EMAIL, HOME))

    await limits.count_sign_in(EMAIL, HOME, known_device="laptop")


async def test_a_known_device_is_limited_wherever_it_is(limits: AttemptLimits) -> None:
    await limits.count_sign_in(EMAIL, HOME, known_device="laptop")
    await limits.count_sign_in(EMAIL, ELSEWHERE, known_device="laptop")

    await refused_for(limits.count_sign_in(EMAIL, "203.0.113.9", known_device="laptop"))
    await limits.count_sign_in(EMAIL, "203.0.113.9", known_device="phone")


async def test_an_address_is_limited_over_all_accounts(limits: AttemptLimits) -> None:
    for number in range(5):
        await limits.count_sign_in(f"person{number}@example.com", HOME)

    await refused_for(limits.count_sign_in("another@example.com", HOME))
    await limits.count_sign_in("another@example.com", ELSEWHERE)


async def test_sign_ups_are_counted_by_themselves(limits: AttemptLimits) -> None:
    for _ in range(2):
        await limits.count_sign_up(HOME)

    assert await refused_for(limits.count_sign_up(HOME)) == 60
    await limits.count_sign_in(EMAIL, HOME)
    await limits.count_sign_up(ELSEWHERE)


async def test_success_clears_that_account_and_address_and_only_its_own_shared_attempt(
    limits: AttemptLimits,
) -> None:
    await limits.count_sign_in("other@example.com", HOME)
    await limits.count_sign_in(EMAIL, HOME)
    succeeded = await limits.count_sign_in(EMAIL, HOME)

    await limits.forgive(succeeded)

    for _ in range(2):
        await limits.count_sign_in(EMAIL, HOME)
    await refused_for(limits.count_sign_in(EMAIL, HOME))
    await limits.count_sign_in("third@example.com", HOME)
    await refused_for(limits.count_sign_in("fourth@example.com", HOME))


async def test_password_changes_are_counted_by_account_and_by_themselves(
    limits: AttemptLimits,
) -> None:
    mine, another = uuid4(), uuid4()
    await limits.count_password_change(mine)
    second = await limits.count_password_change(mine)

    assert await refused_for(limits.count_password_change(mine)) == 120
    await limits.count_password_change(another)
    await limits.count_sign_in(EMAIL, HOME)
    await limits.withdraw(second)
    last = await limits.count_password_change(mine)
    await refused_for(limits.count_password_change(mine))
    await limits.forgive(last)
    for _ in range(2):
        await limits.count_password_change(mine)


@pytest.mark.parametrize(
    "tight", ["login_max_attempts", "login_account_max_attempts", "login_address_max_attempts"]
)
async def test_a_withdrawn_attempt_leaves_the_earlier_ones_counted(
    redis: Redis, limited: Settings, tight: str
) -> None:
    roomy = dict.fromkeys(
        ("login_max_attempts", "login_account_max_attempts", "login_address_max_attempts"), 10
    )
    limits = AttemptLimits(redis, limited.model_copy(update=roomy | {tight: 2}))
    await limits.count_sign_in(EMAIL, HOME)

    await limits.withdraw(await limits.count_sign_in(EMAIL, HOME))

    await limits.count_sign_in(EMAIL, HOME)
    await refused_for(limits.count_sign_in(EMAIL, HOME))


@pytest.mark.parametrize("release", [AttemptLimits.forgive, AttemptLimits.withdraw])
async def test_an_attempt_cannot_be_released_without_the_broker(
    limited: Settings, release: Callable[[AttemptLimits, Attempt], Awaitable[None]]
) -> None:
    settings = limited.model_copy(update={"redis_host": "127.0.0.1", "redis_port": 1})
    redis = create_redis(settings, "applywell-tests")
    try:
        with pytest.raises(AttemptLimitsUnavailableError):
            await release(AttemptLimits(redis, settings), Attempt("member", "own", ("shared",)))
    finally:
        await redis.aclose()


async def test_attempts_at_the_same_moment_cannot_pass_the_limit(limits: AttemptLimits) -> None:
    outcomes = await asyncio.gather(
        *(limits.count_sign_in(EMAIL, HOME) for _ in range(30)), return_exceptions=True
    )

    refused = [outcome for outcome in outcomes if isinstance(outcome, TooManyAttemptsError)]
    assert len(refused) == 28


async def test_keys_name_nobody_and_always_expire(limits: AttemptLimits, redis: Redis) -> None:
    await limits.count_sign_in(EMAIL, HOME)
    await limits.count_sign_up(HOME)

    keys = [key async for key in redis.scan_iter(match=f"{rate_limit.KEY_PREFIX}*")]

    assert len(keys) == 4
    for key in keys:
        members = await redis.zrange(key, 0, -1)
        for private in (b"person", b"example", HOME.encode()):
            assert private not in key
            assert all(private not in member for member in members)
        assert 0 < await redis.pttl(key) <= 600_000


class SilentServer:
    def __init__(self) -> None:
        self.port = 0
        self.open_connections = 0
        self.most_open_connections = 0

    async def swallow(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.open_connections += 1
        self.most_open_connections = max(self.most_open_connections, self.open_connections)
        await reader.read()
        self.open_connections -= 1
        writer.close()


@asynccontextmanager
async def silent_server() -> AsyncGenerator[SilentServer]:
    silent = SilentServer()
    server = await asyncio.start_server(silent.swallow, "127.0.0.1", 0)
    async with server:
        silent.port = server.sockets[0].getsockname()[1]
        yield silent
        server.close_clients()


@pytest.mark.parametrize("answering", [False, True], ids=["nothing-listens", "no-answer"])
async def test_a_broker_that_cannot_be_reached_in_time_is_reported(
    limited: Settings, answering: bool
) -> None:
    async with silent_server() as silent:
        settings = limited.model_copy(
            update={
                "redis_host": "127.0.0.1",
                "redis_port": silent.port if answering else 1,
                "redis_timeout_seconds": 0.2,
            }
        )
        redis = create_redis(settings, "applywell-tests")
        try:
            async with asyncio.timeout(2):
                with pytest.raises(AttemptLimitsUnavailableError):
                    await AttemptLimits(redis, settings).count_sign_up(HOME)
        finally:
            await redis.aclose()


async def test_attempts_share_a_bounded_pool_and_one_time_limit(limited: Settings) -> None:
    async with silent_server() as silent:
        settings = limited.model_copy(
            update={
                "redis_host": "127.0.0.1",
                "redis_port": silent.port,
                "redis_timeout_seconds": 2,
                "redis_pool_size": 1,
            }
        )
        redis = create_redis(settings, "applywell-tests")
        limits = AttemptLimits(redis, settings)
        started = asyncio.get_running_loop().time()
        try:
            outcomes = await asyncio.gather(
                *(limits.count_sign_up(HOME) for _ in range(5)), return_exceptions=True
            )
        finally:
            await redis.aclose()
        took = asyncio.get_running_loop().time() - started

    assert [type(outcome) for outcome in outcomes] == [AttemptLimitsUnavailableError] * 5
    assert silent.most_open_connections == 1
    assert took < 3.5


async def test_the_time_limit_covers_every_step_to_the_broker_together(
    limited: Settings,
) -> None:
    # Each reply arrives in time by itself, but connecting and counting take several.
    async with TcpLink(limited.redis_host, limited.redis_port, reply_delay_seconds=0.3) as link:
        settings = limited.model_copy(
            update={
                "redis_host": "127.0.0.1",
                "redis_port": link.port,
                "redis_timeout_seconds": 0.5,
            }
        )
        redis = create_redis(settings, "applywell-tests")
        try:
            with pytest.raises(AttemptLimitsUnavailableError, match="TimeoutError"):
                await AttemptLimits(redis, settings).count_sign_up(HOME)
        finally:
            await redis.aclose()


async def test_a_lowered_limit_waits_until_the_count_is_below_it(
    redis: Redis, limited: Settings, clock: Clock
) -> None:
    before = limited.model_copy(update={"sign_up_max_attempts": 4})
    for _ in range(4):
        await AttemptLimits(redis, before, clock).count_sign_up(HOME)
        clock.now += 10

    lowered = AttemptLimits(redis, limited, clock)

    # Two of the four must expire, and the third to go was counted 20 seconds in.
    assert await refused_for(lowered.count_sign_up(HOME)) == 40


@pytest.mark.parametrize(
    ("host", "counted_as"),
    [
        (None, "unknown"),
        ("192.0.2.1", "192.0.2.1"),
        ("::ffff:192.0.2.1", "192.0.2.1"),
        ("2001:db8:1:2:aaaa:bbbb:cccc:dddd", "2001:db8:1:2::"),
        ("2001:db8:1:2::1", "2001:db8:1:2::"),
        ("2001:db8:1:3::1", "2001:db8:1:3::"),
        ("fe80::1%eth0", "fe80::"),
        ("a-host-name", "a-host-name"),
    ],
)
def test_an_ipv6_client_is_counted_by_its_network(host: str | None, counted_as: str) -> None:
    assert client_network(host) == counted_as


async def test_attempts_are_counted_in_the_configured_redis_database(
    redis: Redis, limited: Settings
) -> None:
    other = 1 if limited.redis_database == 0 else 0
    elsewhere = create_redis(
        limited.model_copy(update={"redis_database": other}), "applywell-tests"
    )
    try:
        await AttemptLimits(redis, limited).count_sign_up(HOME)

        pattern = f"{rate_limit.KEY_PREFIX}*"
        assert [key async for key in redis.scan_iter(match=pattern)]
        assert not [key async for key in elsewhere.scan_iter(match=pattern)]
    finally:
        await elsewhere.aclose()
