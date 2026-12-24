import asyncio
from collections.abc import AsyncGenerator

from applywell.web.live.broker import Broker

DATABASE_BACK = ": the database is back\n\n"


async def until_the_database_returns(
    broker: Broker, connected: asyncio.Event
) -> AsyncGenerator[str]:
    subscription = broker.subscribe(None)
    try:
        # The listener sends a refresh as it reconnects; nothing received here is passed on.
        while not connected.is_set() and (await subscription.receive()).event != "refresh":
            pass
        yield DATABASE_BACK
    except asyncio.QueueShutDown:
        return
    finally:
        broker.unsubscribe(subscription)
