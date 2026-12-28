"""Passes the pictures of a page in the browser on to one person, never faster than they arrive."""

import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from datetime import UTC, datetime

from applywell.clients.live_channel import LiveChannelError
from applywell.clients.newest import Newest
from applywell.schemas.live_view import PageFrame, ViewMessage
from applywell.web.live.broker import Subscription

logger = logging.getLogger(__name__)


async def frames_until_the_session_ends(
    view: AsyncIterator[ViewMessage], subscription: Subscription, expires_at: datetime
) -> AsyncGenerator[PageFrame]:
    newest: Newest[PageFrame] = Newest()
    endings = [
        asyncio.create_task(_keep_newest(view, newest)),
        asyncio.create_task(_until_closed(subscription)),
        asyncio.create_task(asyncio.sleep((expires_at - datetime.now(UTC)).total_seconds())),
    ]
    try:
        while True:
            frame = asyncio.create_task(newest.take())
            await asyncio.wait([frame, *endings], return_when=asyncio.FIRST_COMPLETED)
            if any(ending.done() for ending in endings):
                frame.cancel()
                return
            yield frame.result()
    finally:
        for ending in endings:
            ending.cancel()
        await asyncio.wait(endings)


async def _keep_newest(view: AsyncIterator[ViewMessage], newest: Newest[PageFrame]) -> None:
    try:
        async for message in view:
            if isinstance(message, PageFrame):
                newest.put(message)
    except LiveChannelError as error:
        logger.warning("A page in the browser is no longer shown (%s)", error)


async def _until_closed(subscription: Subscription) -> None:
    try:
        while True:
            await subscription.receive()
    except asyncio.QueueShutDown:
        return
