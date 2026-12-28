"""When an application is tried again after its preparation came to nothing."""

from applywell.clients.chat_model import (
    AiNotConfiguredError,
    InvalidModelAnswerError,
    ModelProviderError,
    QuotaUsedUpError,
)
from applywell.config import Settings
from applywell.db.applications import put_back_failed_preparation, put_back_waiting_preparation
from applywell.db.connection import Database
from applywell.schemas.applications import ApplicationClaim

type PreparationProblem = AiNotConfiguredError | ModelProviderError | InvalidModelAnswerError

PREPARATION_PROBLEMS = (AiNotConfiguredError, ModelProviderError, InvalidModelAnswerError)


def may_ask_the_model(claim: ApplicationClaim, settings: Settings) -> bool:
    """After too many failures the person answers what the model would have."""
    return claim.attempt <= settings.application_max_attempts


async def put_back_after(
    error: PreparationProblem, claim: ApplicationClaim, *, database: Database, settings: Settings
) -> None:
    if blames_the_work(error):
        await put_back_broken(claim, database=database, settings=settings)
        return
    delay = seconds_until_the_ai_serves(error, settings)
    async with database.unit_of_work() as session:
        await put_back_waiting_preparation(session, claim, delay)


async def put_back_broken(
    claim: ApplicationClaim, *, database: Database, settings: Settings
) -> None:
    delay: float = settings.application_wait_seconds
    if may_ask_the_model(claim, settings):
        delay = seconds_after_failure(claim.attempt, settings)
    async with database.unit_of_work() as session:
        await put_back_failed_preparation(session, claim, delay)


def seconds_until_the_ai_serves(error: PreparationProblem, settings: Settings) -> float:
    stated = error.wait_seconds if isinstance(error, QuotaUsedUpError) else None
    # A stated wait can be a few seconds, too short for the limit of a minute to refill.
    return (
        max(stated, settings.application_retry_seconds)
        if stated
        else settings.application_wait_seconds
    )


def seconds_after_failure(attempt: int, settings: Settings) -> float:
    doubled = settings.application_retry_seconds * 2 ** (attempt - 1)
    return min(settings.application_wait_seconds, doubled)


def blames_the_work(error: PreparationProblem) -> bool:
    """False when it says something about the AI only, and another try costs nothing."""
    if isinstance(error, ModelProviderError):
        return error.blames_the_call
    return isinstance(error, InvalidModelAnswerError)
