"""Counts how often a person who is signed in gets their own password wrong."""

import logging
from collections.abc import AsyncGenerator, Awaitable
from contextlib import asynccontextmanager
from uuid import UUID

from applywell.db.accounts import AccountExistsError
from applywell.db.connection import DATABASE_UNAVAILABLE
from applywell.services.accounts import SessionEndedError, UnchangedPasswordError
from applywell.services.address_change import SameAddressError
from applywell.services.passwords import (
    PasswordHashingUnavailableError,
    UnreadablePasswordHashError,
)
from applywell.services.rate_limit import AttemptLimitsUnavailableError
from applywell.web.context import AppContext

_PASSWORD_WAS_RIGHT = (UnchangedPasswordError, SameAddressError, AccountExistsError)
_NOT_DECIDED: tuple[type[Exception], ...] = (
    PasswordHashingUnavailableError,
    SessionEndedError,
    UnreadablePasswordHashError,
    *DATABASE_UNAVAILABLE,
)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def counting_own_password(context: AppContext, account_id: UUID) -> AsyncGenerator[None]:
    """Only a wrong password stays counted."""
    limits = context.attempt_limits
    attempt = await limits.count_password_change(account_id)
    try:
        yield
    except _PASSWORD_WAS_RIGHT:
        await _release(limits.forgive(attempt))
        raise
    except _NOT_DECIDED:
        await _release(limits.withdraw(attempt))
        raise
    await _release(limits.forgive(attempt))


async def _release(releasing: Awaitable[None]) -> None:
    try:
        await releasing
    except AttemptLimitsUnavailableError as error:
        # What was asked for is settled by now, and a count that stays only limits sooner.
        logger.warning("A password change stays counted (%s)", error)
