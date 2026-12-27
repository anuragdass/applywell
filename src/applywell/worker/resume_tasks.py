import logging
from functools import partial
from uuid import UUID

from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded

from applywell.clients.chat_model import (
    CutOffAnswerError,
    EmptyAnswerError,
    ModelProviderError,
)
from applywell.db.connection import DATABASE_UNAVAILABLE
from applywell.db.resumes import claim_resume_reading, due_resume_ids
from applywell.schemas.stored_resumes import ResumeClaim
from applywell.services.resume_reading import (
    READING_PROBLEMS,
    read_claimed_resume,
    record_breakage,
    record_overrun,
)
from applywell.services.resume_text.errors import ResumeTextError
from applywell.services.resumes import give_up_if_interrupted
from applywell.worker.queues import RESUME_QUEUE, waiting_messages
from applywell.worker.runtime import WorkerRuntime, run_in_worker, run_slow_in_worker
from applywell.worker.withheld import WithheldError, withheld

SWEEP_RESUMES_TASK = "applywell.sweep_resumes"
READ_RESUME_TASK = "applywell.read_resume"

logger = logging.getLogger(__name__)


class ResumeReadingBrokeError(WithheldError):
    """Stands for an unexpected error, whose message could quote the resume."""


async def _claim_resume(resume_id: UUID, runtime: WorkerRuntime) -> ResumeClaim | None:
    lease_seconds = runtime.settings.resume_reading_lease_seconds
    async with runtime.database.unit_of_work() as session:
        return await claim_resume_reading(session, resume_id, lease_seconds)


async def _give_up_if_interrupted(claim: ResumeClaim, runtime: WorkerRuntime) -> bool:
    return await give_up_if_interrupted(claim, database=runtime.database, settings=runtime.settings)


async def _read(claim: ResumeClaim, runtime: WorkerRuntime) -> None:
    await read_claimed_resume(claim, database=runtime.database, settings=runtime.settings)


async def _record_overrun(claim: ResumeClaim, runtime: WorkerRuntime) -> None:
    await record_overrun(claim, database=runtime.database, settings=runtime.settings)


async def _record_breakage(claim: ResumeClaim, runtime: WorkerRuntime) -> None:
    await record_breakage(claim, database=runtime.database, settings=runtime.settings)


async def _sweep_resumes(runtime: WorkerRuntime) -> None:
    # Nothing is added to a waiting line: each copy would take a turn from the slow worker.
    if waiting_messages(read_resume.app, RESUME_QUEUE):
        return
    async with runtime.database.unit_of_work() as session:
        resume_ids = await due_resume_ids(session, runtime.settings.resume_sweep_limit)
    for resume_id in resume_ids:
        read_resume.apply_async((str(resume_id),))


def _log_problem(resume_id: UUID, problem: Exception) -> None:
    level, kind = logging.WARNING, type(problem).__name__
    match problem:
        case CutOffAnswerError():
            kind = f"{kind}, see LLM_MAX_OUTPUT_TOKENS"
        case EmptyAnswerError():
            kind = f"{kind}, perhaps out of room: see LLM_MAX_OUTPUT_TOKENS"
        case ModelProviderError():
            kind = f"{kind}, {problem.cause}"
            if problem.raised_at:
                level, kind = logging.ERROR, f"{kind} at {problem.raised_at}"
        case ResumeTextError():
            kind = f"{kind}, {problem.problem}"
    logger.log(level, "Resume %s not read (%s)", resume_id, kind)


def _read_claimed(claim: ResumeClaim) -> None:
    try:
        run_slow_in_worker(partial(_read, claim))
    except READING_PROBLEMS as error:
        _log_problem(claim.resume_id, error)
        return
    except TimeoutError, SoftTimeLimitExceeded:
        run_in_worker(partial(_record_overrun, claim))
        raise
    except DATABASE_UNAVAILABLE:
        raise
    except Exception as error:
        broke = withheld(error, ResumeReadingBrokeError)
    else:
        return
    # Logged before it is recorded: without the database, this is all that is left of it.
    logger.error("Resume %s not read, something broke", claim.resume_id, exc_info=broke)
    run_in_worker(partial(_record_breakage, claim))
    # Raised outside the handler, so the error and its message are not attached as context.
    raise broke


def _read_if_due(resume_id: UUID) -> None:
    claim = run_in_worker(partial(_claim_resume, resume_id))
    if claim is None:
        return
    if run_in_worker(partial(_give_up_if_interrupted, claim)):
        logger.warning("Resume %s not read (interrupted_too_often)", claim.resume_id)
        return
    _read_claimed(claim)


@shared_task(name=SWEEP_RESUMES_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def sweep_resumes() -> None:
    try:
        run_in_worker(_sweep_resumes)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Due resumes not read, the database is unreachable (%s)", type(error).__name__
        )
        raise


@shared_task(name=READ_RESUME_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def read_resume(resume_id: str) -> None:
    identifier = UUID(resume_id)
    try:
        _read_if_due(identifier)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Resume %s not read, the database did not complete the work (%s)",
            identifier,
            type(error).__name__,
        )
        raise
