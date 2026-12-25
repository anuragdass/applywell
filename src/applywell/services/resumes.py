import asyncio
import hashlib
from uuid import UUID

from applywell.config import Settings
from applywell.db import resumes
from applywell.db.connection import Database
from applywell.schemas.resumes import ResumeLimits, ResumeProblem
from applywell.schemas.stored_resumes import (
    NewResume,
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
        return await resumes.keep_resume(session, account_id, resume, digest.digest())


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
