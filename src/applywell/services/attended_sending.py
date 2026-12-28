"""Hands the filled-in page of an employer to the person, who finishes it and sends it."""

import asyncio
import logging
from collections.abc import AsyncIterator, Coroutine
from functools import partial

from applywell.clients.live_channel import LiveChannel, LiveChannelError
from applywell.clients.live_page import LivePage
from applywell.clients.newest import Newest
from applywell.config import Settings
from applywell.db.submissions import reopen_sending
from applywell.schemas.live_view import HandMoves, NothingNew, PageFrame, ViewMessage
from applywell.schemas.submissions import SubmissionClaim
from applywell.services.application_sending import (
    FilledPage,
    Outcome,
    SendingTools,
    put_back,
    take_to_the_employer,
)

_NEXT_LOOK_SECONDS = 0.5

logger = logging.getLogger(__name__)


class Audience:
    """Whether somebody looks at the page: whatever is shown says to how many it was."""

    def __init__(self, channel: LiveChannel, settings: Settings) -> None:
        self._channel = channel
        self._settings = settings
        self._clock = asyncio.get_running_loop()
        self._last_seen = self._clock.time()
        self.has_left = asyncio.Event()

    async def has_come(self) -> bool:
        while not await self._sees(NothingNew()):
            if self._unseen_for() > self._settings.live_view_arrival_seconds:
                return False
            await asyncio.sleep(_NEXT_LOOK_SECONDS)
        return True

    async def follow(self, frames: Newest[PageFrame]) -> None:
        self._last_seen = self._clock.time()
        while self._unseen_for() <= self._settings.live_view_absence_seconds:
            await self._sees(await self._next(frames))
            await asyncio.sleep(1 / self._settings.live_view_frames_per_second)

    async def _next(self, frames: Newest[PageFrame]) -> ViewMessage:
        try:
            async with asyncio.timeout(self._settings.live_view_quiet_seconds):
                return await frames.take()
        except TimeoutError:
            return NothingNew()

    async def _sees(self, message: ViewMessage) -> bool:
        seen = await self._channel.show(message) > 0
        if seen:
            self._last_seen = self._clock.time()
        return seen

    def _unseen_for(self) -> float:
        return self._clock.time() - self._last_seen


async def attend_application(claim: SubmissionClaim, tools: SendingTools) -> None:
    """Opens nothing unless somebody waits for it."""
    channel = LiveChannel(tools.redis, claim.submission_id)
    try:
        async with channel.hands() as hands:
            audience = Audience(channel, tools.settings)
            if await audience.has_come():
                hand_over = partial(_hand_over, claim, tools, audience, hands)
                await take_to_the_employer(claim, tools, hand_over)
                return
    except LiveChannelError as error:
        logger.error("Application %s cannot be shown (%s)", claim.submission_id, error)
    await put_back(claim, database=tools.database, settings=tools.settings)


async def _hand_over(
    claim: SubmissionClaim,
    tools: SendingTools,
    audience: Audience,
    hands: AsyncIterator[HandMoves],
    filled: FilledPage,
) -> Outcome:
    async def reopen() -> bool:
        async with tools.database.unit_of_work() as session:
            return await reopen_sending(session, claim)

    live = LivePage(
        filled.page,
        picture_quality=tools.settings.live_view_picture_quality,
        sends_an_application=filled.form.sends_an_application,
    )
    closing = asyncio.get_running_loop().call_at(filled.must_end_at, audience.has_left.set)
    async with live.shown(), asyncio.TaskGroup() as group:
        following = [
            group.create_task(_until_lost(work, claim, audience))
            for work in (audience.follow(live.frames), _obey(hands, live))
        ]
        try:
            return await filled.form.follow_the_person(filled.begin, reopen, audience.has_left)
        finally:
            closing.cancel()
            for task in following:
                task.cancel()


async def _obey(hands: AsyncIterator[HandMoves], live: LivePage) -> None:
    async for hand in hands:
        for move in hand.moves:
            await live.do(move)


async def _until_lost(
    work: Coroutine[object, None, None], claim: SubmissionClaim, audience: Audience
) -> None:
    """What the person has already sent is still waited for, so that its outcome is recorded."""
    try:
        await work
    except LiveChannelError as error:
        logger.error("Application %s is no longer shown (%s)", claim.submission_id, error)
    finally:
        audience.has_left.set()
