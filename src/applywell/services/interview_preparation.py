"""Prepares an interview that a person asked for, and records what became of it."""

from datetime import date

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.interviews import (
    finish_interview,
    load_interview_basis,
    put_back_interview,
)
from applywell.schemas.interviews import InterviewClaim
from applywell.services.interview_questions import write_interview_questions
from applywell.services.preparation_waits import (
    PreparationProblem,
    blames_the_work,
    seconds_after_failure,
    seconds_until_the_ai_serves,
)


async def prepare_interview(
    claim: InterviewClaim, *, today: date, database: Database, settings: Settings
) -> None:
    async with database.consistent_reads() as session:
        basis = await load_interview_basis(session, claim)
    questions = await write_interview_questions(basis, today=today, settings=settings)
    async with database.unit_of_work() as session:
        await finish_interview(session, claim, questions)


async def put_back_interview_after(
    error: PreparationProblem, claim: InterviewClaim, *, database: Database, settings: Settings
) -> None:
    if blames_the_work(error):
        await record_failed_interview(claim, database=database, settings=settings)
        return
    delay = seconds_until_the_ai_serves(error, settings)
    async with database.unit_of_work() as session:
        await put_back_interview(session, claim, delay, counts=False)


async def record_failed_interview(
    claim: InterviewClaim, *, database: Database, settings: Settings
) -> None:
    async with database.unit_of_work() as session:
        if claim.attempt >= settings.application_max_attempts:
            await finish_interview(session, claim, ())
        else:
            delay = seconds_after_failure(claim.attempt, settings)
            await put_back_interview(session, claim, delay, counts=True)


async def give_up_on_interview(
    claim: InterviewClaim, *, database: Database, settings: Settings
) -> bool:
    """An attempt that ended together with its process was counted, but not recorded as failed."""
    if claim.attempt <= settings.application_max_attempts:
        return False
    async with database.unit_of_work() as session:
        await finish_interview(session, claim, ())
    return True
