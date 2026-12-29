import asyncio
import hashlib
from datetime import datetime
from uuid import UUID

from applywell.config import Settings
from applywell.db import resumes, skipped_questions
from applywell.db.connection import Database
from applywell.db.events import publish_event
from applywell.schemas.events import ProfileChanged
from applywell.schemas.profile import RESUME_QUESTION
from applywell.schemas.resumes import ResumeLimits, ResumeProblem
from applywell.schemas.stored_resumes import (
    NewResume,
    ReadAgainOutcome,
    ReadingFailure,
    ResumeClaim,
    ResumeFailure,
    ResumeSummary,
)
from applywell.services.resume_text.errors import ResumeTextError
from applywell.services.resume_text.formats import recognise_format
from applywell.services.resume_text.reader import DEFAULT_LIMITS


async def keep_resume(
    account_id: UUID,
    file_name: str,
    content: bytes,
    *,
    database: Database,
    limits: ResumeLimits = DEFAULT_LIMITS,
) -> ResumeSummary:
    if not content:
        raise ResumeTextError(ResumeProblem.DAMAGED)
    if len(content) > limits.max_bytes:
        raise ResumeTextError(ResumeProblem.TOO_LARGE)
    resume = NewResume(format=recognise_format(content), file_name=file_name, content=content)
    digest = await asyncio.to_thread(hashlib.sha256, content)
    async with database.unit_of_work() as session:
        # Keeping publishes an event, whose lock is held until commit, so it comes last.
        await skipped_questions.remove_skipped_question(session, account_id, RESUME_QUESTION)
        return await resumes.keep_resume(session, account_id, resume, digest.digest())


async def read_resume_again(
    account_id: UUID, resume_id: UUID, uploaded_at: datetime, *, database: Database
) -> ReadAgainOutcome:
    async with database.unit_of_work() as session:
        return await resumes.read_resume_again(session, account_id, resume_id, uploaded_at)


async def skip_resume_unless_stored(account_id: UUID, *, database: Database) -> None:
    async with database.unit_of_work() as session:
        if await resumes.find_resume_summary(session, account_id) is None:
            await skipped_questions.add_skipped_questions(session, account_id, {RESUME_QUESTION})
            await publish_event(session, account_id, ProfileChanged())


async def find_resume(account_id: UUID, *, database: Database) -> ResumeSummary | None:
    async with database.unit_of_work() as session:
        return await resumes.find_resume_summary(session, account_id)


async def has_resume_or_skipped_it(account_id: UUID, *, database: Database) -> bool:
    async with database.unit_of_work() as session:
        if await resumes.find_resume_summary(session, account_id):
            return True
        skipped = await skipped_questions.list_skipped_questions(session, account_id)
    return RESUME_QUESTION in skipped.kinds


async def give_up_if_interrupted(
    claim: ResumeClaim, *, database: Database, settings: Settings
) -> bool:
    if claim.attempt <= settings.resume_reading_max_attempts:
        return False
    async with database.unit_of_work() as session:
        await resumes.fail_resume_reading(session, claim, ReadingFailure.INTERRUPTED_TOO_OFTEN)
    return True


async def retry_failed_resume_reading(
    claim: ResumeClaim,
    failure: ResumeFailure,
    delay_seconds: float,
    *,
    database: Database,
    settings: Settings,
) -> None:
    async with database.unit_of_work() as session:
        if claim.attempt < settings.resume_reading_max_attempts:
            await resumes.put_back_failed_resume_reading(session, claim, delay_seconds)
        else:
            await resumes.fail_resume_reading(session, claim, failure)
