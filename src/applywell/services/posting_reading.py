from applywell.clients.chat_model import (
    AiNotConfiguredError,
    InvalidModelAnswerError,
    ModelProviderError,
    QuotaUsedUpError,
)
from applywell.config import Settings
from applywell.db import posting_readings
from applywell.db.connection import Database
from applywell.schemas.requirements import PostingClaim, PostingReadingFailure
from applywell.services.posting_requirements import (
    PostingTooLongError,
    UnsupportedLanguageError,
    extract_posting_requirements,
)

POSTING_READING_PROBLEMS = (
    PostingTooLongError,
    UnsupportedLanguageError,
    AiNotConfiguredError,
    ModelProviderError,
    InvalidModelAnswerError,
)


async def read_claimed_posting(
    claim: PostingClaim, *, database: Database, settings: Settings
) -> None:
    """Records every outcome; a reading that gave nothing is raised after it is recorded."""
    try:
        requirements = await extract_posting_requirements(claim.title, claim.description, settings)
    except PostingTooLongError:
        await _fail(claim, PostingReadingFailure.TOO_LONG, database)
        raise
    except UnsupportedLanguageError:
        await _fail(claim, PostingReadingFailure.NOT_ENGLISH, database)
        raise
    except QuotaUsedUpError as error:
        await _wait(claim, error.wait_seconds, database=database, settings=settings)
        raise
    except AiNotConfiguredError:
        await _wait(claim, None, database=database, settings=settings)
        raise
    except ModelProviderError as error:
        # An outage or a wrong setting says nothing about this posting and costs it no attempt.
        if error.blames_the_call:
            await _retry(
                claim, PostingReadingFailure.AI_UNUSABLE, database=database, settings=settings
            )
        else:
            await _wait(claim, None, database=database, settings=settings)
        raise
    except InvalidModelAnswerError:
        await _retry(claim, PostingReadingFailure.AI_UNUSABLE, database=database, settings=settings)
        raise
    async with database.unit_of_work() as session:
        await posting_readings.finish_posting_reading(session, claim, requirements)


async def give_up_if_interrupted(
    claim: PostingClaim, *, database: Database, settings: Settings
) -> bool:
    if claim.attempt <= settings.posting_reading_max_attempts:
        return False
    await _fail(claim, PostingReadingFailure.INTERRUPTED_TOO_OFTEN, database)
    return True


async def record_overrun(claim: PostingClaim, *, database: Database, settings: Settings) -> None:
    await _retry(
        claim, PostingReadingFailure.READING_TIMED_OUT, database=database, settings=settings
    )


async def record_breakage(claim: PostingClaim, *, database: Database, settings: Settings) -> None:
    await _retry(claim, PostingReadingFailure.INTERNAL_ERROR, database=database, settings=settings)


async def _retry(
    claim: PostingClaim,
    failure: PostingReadingFailure,
    *,
    database: Database,
    settings: Settings,
) -> None:
    if claim.attempt >= settings.posting_reading_max_attempts:
        await _fail(claim, failure, database)
        return
    doubled = settings.posting_reading_retry_seconds * 2 ** (claim.attempt - 1)
    delay = min(doubled, settings.posting_reading_wait_seconds)
    async with database.unit_of_work() as session:
        await posting_readings.put_back_failed_posting_reading(session, claim, delay)


async def _wait(
    claim: PostingClaim, stated_seconds: float | None, *, database: Database, settings: Settings
) -> None:
    # A stated wait can be a few seconds, too short for the limit of a minute to refill.
    delay = (
        max(stated_seconds, settings.posting_reading_retry_seconds)
        if stated_seconds
        else settings.posting_reading_wait_seconds
    )
    async with database.unit_of_work() as session:
        await posting_readings.wait_for_ai(session, claim, delay)


async def _fail(claim: PostingClaim, failure: PostingReadingFailure, database: Database) -> None:
    async with database.unit_of_work() as session:
        await posting_readings.fail_posting_reading(session, claim, failure)
