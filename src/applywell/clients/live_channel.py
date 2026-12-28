"""Carries a page to the person who finishes it, and their hand back. Nothing of it is stored."""

from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from pydantic import TypeAdapter
from redis.asyncio import Redis
from redis.exceptions import RedisError

from applywell.schemas.live_view import HandMoves, ViewMessage

_VIEW: TypeAdapter[ViewMessage] = TypeAdapter(ViewMessage)
_HANDS: TypeAdapter[HandMoves] = TypeAdapter(HandMoves)


class LiveChannelError(Exception):
    pass


class LiveChannel:
    def __init__(self, redis: Redis, submission_id: UUID) -> None:
        self._redis = redis
        self._view = f"applywell:live:{submission_id}:view"
        self._hands = f"applywell:live:{submission_id}:hands"

    async def show(self, message: ViewMessage) -> int:
        """To how many people it was shown."""
        return await self._publish(self._view, _VIEW.dump_json(message))

    async def act(self, moves: HandMoves) -> bool:
        """False when no page is open that they could act on."""
        return await self._publish(self._hands, _HANDS.dump_json(moves)) > 0

    @asynccontextmanager
    async def view(self) -> AsyncGenerator[AsyncIterator[ViewMessage]]:
        async with self._listening(self._view, _VIEW) as messages:
            yield messages

    @asynccontextmanager
    async def hands(self) -> AsyncGenerator[AsyncIterator[HandMoves]]:
        async with self._listening(self._hands, _HANDS) as messages:
            yield messages

    async def _publish(self, channel: str, message: bytes) -> int:
        try:
            return int(await self._redis.publish(channel, message))
        except RedisError as error:
            raise LiveChannelError(type(error).__name__) from None

    @asynccontextmanager
    async def _listening[T](
        self, channel: str, kind: TypeAdapter[T]
    ) -> AsyncGenerator[AsyncIterator[T]]:
        async with self._redis.pubsub(ignore_subscribe_messages=True) as listener:
            try:
                await listener.subscribe(channel)
            except RedisError as error:
                raise LiveChannelError(type(error).__name__) from None

            async def messages() -> AsyncIterator[T]:
                try:
                    async for message in listener.listen():
                        yield kind.validate_json(message["data"])
                except RedisError as error:
                    raise LiveChannelError(type(error).__name__) from None

            yield messages()
