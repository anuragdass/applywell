import asyncio
from collections.abc import AsyncGenerator
from uuid import UUID, uuid4

import pytest
from redis.asyncio import Redis

from applywell.clients.live_channel import LiveChannel, LiveChannelError
from applywell.clients.redis_client import create_redis
from applywell.config import Settings
from applywell.schemas.live_view import HandMoves, KeyPress, NothingNew, PageFrame, Typing
from tests.conftest import eventually

FRAME = PageFrame(width=390, height=600, picture="/9j/")
MOVES = HandMoves(moves=(Typing(text="7"), KeyPress(key="Tab")))


@pytest.fixture
async def redis(settings: Settings) -> AsyncGenerator[Redis]:
    quick = settings.model_copy(update={"redis_timeout_seconds": 0.5})
    async with create_redis(quick, "test-live") as client:
        yield client


@pytest.fixture
def submission_id() -> UUID:
    return uuid4()


async def test_everyone_who_looks_gets_the_page_and_is_counted(
    redis: Redis, submission_id: UUID
) -> None:
    channel = LiveChannel(redis, submission_id)
    assert await channel.show(FRAME) == 0

    async with channel.view() as one, channel.view() as other:
        assert await channel.show(FRAME) == 2
        assert await channel.show(NothingNew()) == 2
        assert [await anext(one), await anext(one)] == [FRAME, NothingNew()]
        assert await anext(other) == FRAME


async def test_a_hand_reaches_only_the_page_it_is_meant_for(
    redis: Redis, submission_id: UUID
) -> None:
    channel, other = LiveChannel(redis, submission_id), LiveChannel(redis, uuid4())
    assert not await channel.act(MOVES)

    async with channel.hands() as hands, other.hands():
        assert await channel.act(MOVES)
        assert await anext(hands) == MOVES
        assert await redis.keys("applywell:live:*") == []


async def test_waiting_for_a_page_outlasts_the_time_limit_of_other_calls(
    redis: Redis, submission_id: UUID
) -> None:
    channel = LiveChannel(redis, submission_id)
    async with channel.view() as view:
        waiting = asyncio.ensure_future(anext(view))
        await asyncio.sleep(1)
        await channel.show(FRAME)

        assert await waiting == FRAME


async def test_who_stops_looking_is_not_counted(redis: Redis, submission_id: UUID) -> None:
    channel = LiveChannel(redis, submission_id)
    async with channel.view():
        pass

    async def nobody() -> bool:
        return await channel.show(FRAME) == 0

    await eventually(nobody, 2)


async def test_a_lost_connection_is_said_without_what_was_carried(submission_id: UUID) -> None:
    nowhere = Settings().model_copy(update={"redis_port": 1, "redis_timeout_seconds": 0.5})
    async with create_redis(nowhere, "test-live") as client:
        channel = LiveChannel(client, submission_id)

        with pytest.raises(LiveChannelError) as failed:
            await channel.act(HandMoves(moves=(Typing(text="secret-91c4"),)))
        with pytest.raises(LiveChannelError):
            async with channel.view():
                pass

    assert "secret" not in str(failed.value)
    assert failed.value.__suppress_context__
