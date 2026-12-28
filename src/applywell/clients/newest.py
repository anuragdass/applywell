import asyncio


class Newest[T]:
    """Holds one value for a slow taker. A newer one takes the place of one not yet taken."""

    def __init__(self) -> None:
        self._held: asyncio.Queue[T] = asyncio.Queue(1)

    def put(self, value: T) -> None:
        if self._held.full():
            self._held.get_nowait()
        self._held.put_nowait(value)

    async def take(self) -> T:
        return await self._held.get()
