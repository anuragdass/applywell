import secrets
from functools import partial

from pydantic import ValidationError

from applywell.clients.chat_model import (
    AiNotConfiguredError,
    InvalidModelAnswerError,
    ModelProviderError,
    QuotaUsedUpError,
)
from applywell.config import Settings
from applywell.db import resumes
from applywell.db.connection import Database
from applywell.schemas.resumes import ResumeProblem
from applywell.schemas.stored_resumes import (
    ReadingFailure,
    ReadingWait,
    ResumeClaim,
    ResumeFailure,
    ResumeFile,
    ResumeReading,
)
from applywell.services.resume_facts import (
    NoFactsFoundError,
    ResumeQuestions,
    ResumeTooLongError,
    TooManyPagesToCopyError,
    copy_scanned_resume,
    extract_resume_facts,
    require_readable_length,
    text_behind_evidence,
    with_settled_pages,
)
from applywell.services.resume_proposals import not_yet_confirmed, resume_proposals
from applywell.services.resume_text.errors import ResumeTextError
from applywell.services.resume_text.reader import read_resume
from applywell.services.resumes import retry_failed_resume_reading
from applywell.services.scan_permissions import are_scans_allowed

READING_PROBLEMS = (
    ResumeTextError,
    ResumeTooLongError,
    TooManyPagesToCopyError,
    NoFactsFoundError,
    AiNotConfiguredError,
    ModelProviderError,
    InvalidModelAnswerError,
)
# Delays are stretched by up to this share, so that many resumes do not come back at once.
_SPREAD = 0.1


async def read_claimed_resume(
    claim: ResumeClaim, *, database: Database, settings: Settings
) -> None:
    """Records every outcome; a reading that gave no facts is raised after it is recorded."""
    async with database.unit_of_work() as session:
        file = await resumes.load_claimed_resume_file(session, claim)
        may_copy_scan = await are_scans_allowed(session, claim.account_id, settings)
    if file is None:
        return
    try:
        reading = await _reading_of(file, settings, may_copy_scan=may_copy_scan)
    except ResumeTextError as error:
        # The time a file takes also depends on how busy the machine is.
        if error.problem is ResumeProblem.TOOK_TOO_LONG:
            await _retry(claim, error.problem, database=database, settings=settings)
        else:
            await _fail(claim, error.problem, database)
        raise
    except ResumeTooLongError, TooManyPagesToCopyError:
        await _fail(claim, ReadingFailure.TOO_LONG_FOR_AI, database)
        raise
    except NoFactsFoundError:
        await _fail(claim, ReadingFailure.NO_FACTS_FOUND, database)
        raise
    except QuotaUsedUpError as error:
        stated = error.wait_seconds or 0
        await _wait(claim, database=database, settings=settings, stated_seconds=stated)
        raise
    except AiNotConfiguredError:
        await _wait(claim, database=database, settings=settings)
        raise
    except ModelProviderError as error:
        # An outage or a wrong setting says nothing about this resume and costs it no attempt.
        if error.blames_the_call:
            await _retry(claim, ReadingFailure.AI_UNUSABLE, database=database, settings=settings)
        else:
            await _wait(claim, database=database, settings=settings)
        raise
    except InvalidModelAnswerError:
        await _retry(claim, ReadingFailure.AI_UNUSABLE, database=database, settings=settings)
        raise
    proposals = resume_proposals(reading.facts)
    facts = reading.facts.model_copy(
        update={"dropped": (*reading.facts.dropped, *proposals.dropped)}
    )
    async with database.unit_of_work() as session:
        await resumes.finish_resume_reading(
            session,
            claim,
            reading.model_copy(update={"facts": facts}),
            partial(not_yet_confirmed, proposals.facts),
        )


async def record_overrun(claim: ResumeClaim, *, database: Database, settings: Settings) -> None:
    await _retry(claim, ReadingFailure.READING_TIMED_OUT, database=database, settings=settings)


async def record_breakage(claim: ResumeClaim, *, database: Database, settings: Settings) -> None:
    await _retry(claim, ReadingFailure.INTERNAL_ERROR, database=database, settings=settings)


async def _reading_of(
    file: ResumeFile, settings: Settings, *, may_copy_scan: bool
) -> ResumeReading:
    questions = ResumeQuestions(settings)
    from_pictures = False
    try:
        resume = await read_resume(file.content)
    except ResumeTextError as error:
        is_scan = error.problem is ResumeProblem.NO_TEXT and file.format == "pdf"
        if not (is_scan and may_copy_scan):
            raise
        from_pictures = True
    if from_pictures:
        resume = await copy_scanned_resume(file.content, settings, questions)
    require_readable_length(resume, settings)
    resume = await with_settled_pages(resume, settings, questions)
    facts = await extract_resume_facts(resume, settings, questions)
    facts = facts.model_copy(update={"from_pictures": from_pictures})
    try:
        return ResumeReading(text=text_behind_evidence(resume), facts=facts)
    except ValidationError:
        raise ResumeTextError(ResumeProblem.DAMAGED) from None


async def _retry(
    claim: ResumeClaim, failure: ResumeFailure, *, database: Database, settings: Settings
) -> None:
    doubled = settings.resume_reading_retry_seconds * 2 ** (claim.attempt - 1)
    delay = min(doubled, settings.resume_reading_wait_seconds) * _stretch()
    await retry_failed_resume_reading(claim, failure, delay, database=database, settings=settings)


async def _wait(
    claim: ResumeClaim, *, database: Database, settings: Settings, stated_seconds: float = 0
) -> None:
    wait = ReadingWait(
        shortest_seconds=settings.resume_reading_retry_seconds,
        longest_seconds=settings.resume_reading_wait_seconds,
        stated_seconds=stated_seconds,
        stretch=_stretch(),
    )
    async with database.unit_of_work() as session:
        await resumes.wait_to_read_resume(session, claim, wait)


async def _fail(claim: ResumeClaim, failure: ResumeFailure, database: Database) -> None:
    async with database.unit_of_work() as session:
        await resumes.fail_resume_reading(session, claim, failure)


def _stretch() -> float:
    return secrets.SystemRandom().uniform(1, 1 + _SPREAD)
