"""What a person sees of the preparation for an interview."""

from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.connection import Database
from applywell.db.interviews import ask_for_interview, find_interview
from applywell.schemas.applications import WantedJob
from applywell.schemas.interviews import Interview
from applywell.schemas.submission_states import BEGUN_STATES
from applywell.services.applications import ApplicationView, view_application


@dataclass(frozen=True, slots=True)
class InterviewView:
    application: ApplicationView
    interview: Interview | None = field(repr=False)
    can_ask: bool
    """Once the person has applied, for a job whose post has been read."""


def can_prepare_for_interview(application: ApplicationView) -> bool:
    return application.wanted.submission in BEGUN_STATES and application.post_was_read


async def read_interview(job: WantedJob, *, database: Database) -> InterviewView:
    async with database.consistent_reads() as session:
        return await _view(session, job)


async def prepare_for_interview(job: WantedJob, *, database: Database) -> bool:
    """False when there is nothing it could rest on."""
    async with database.unit_of_work() as session:
        if not (await _view(session, job)).can_ask:
            return False
        await ask_for_interview(session, job)
        return True


async def _view(session: AsyncSession, job: WantedJob) -> InterviewView:
    application = await view_application(session, job)
    return InterviewView(
        application,
        await find_interview(session, job),
        can_ask=can_prepare_for_interview(application),
    )
