import logging
from functools import partial
from uuid import UUID

from celery import shared_task

from applywell.db.connection import DATABASE_UNAVAILABLE
from applywell.db.skill_matches import (
    add_missing_skill_match_states,
    claim_skill_matching,
    due_skill_matching_ids,
)
from applywell.schemas.skills import SkillMatchingClaim
from applywell.services.skill_matching import give_up_if_interrupted, match_claimed_skills
from applywell.worker.runtime import WorkerRuntime, run_in_worker

SWEEP_SKILL_MATCHES_TASK = "applywell.sweep_skill_matches"
MATCH_SKILLS_TASK = "applywell.match_skills"

logger = logging.getLogger(__name__)


class SkillMatchingBrokeError(Exception):
    """Stands for an unexpected error, whose message could quote a skill."""


async def _claim_matching(account_id: UUID, runtime: WorkerRuntime) -> SkillMatchingClaim | None:
    lease_seconds = runtime.settings.skill_match_lease_seconds
    async with runtime.database.unit_of_work() as session:
        return await claim_skill_matching(session, account_id, lease_seconds)


async def _give_up_if_interrupted(claim: SkillMatchingClaim, runtime: WorkerRuntime) -> bool:
    return await give_up_if_interrupted(claim, database=runtime.database, settings=runtime.settings)


async def _match(claim: SkillMatchingClaim, runtime: WorkerRuntime) -> None:
    await match_claimed_skills(claim, database=runtime.database, settings=runtime.settings)


async def _queue_due_matching(runtime: WorkerRuntime) -> None:
    # Accounts that had skills before this was installed have no state until one is made here.
    async with runtime.database.unit_of_work() as session:
        await add_missing_skill_match_states(session)
    async with runtime.database.unit_of_work() as session:
        account_ids = await due_skill_matching_ids(
            session, runtime.settings.skill_match_sweep_limit
        )
    for account_id in account_ids:
        match_skills.apply_async(
            (str(account_id),), expires=runtime.settings.skill_match_sweep_interval_seconds
        )


def _match_if_due(account_id: UUID) -> None:
    claim = run_in_worker(partial(_claim_matching, account_id))
    if claim is None:
        return
    if run_in_worker(partial(_give_up_if_interrupted, claim)):
        logger.warning("Skills of account %s not matched (interrupted_too_often)", account_id)
        return
    run_in_worker(partial(_match, claim))


@shared_task(name=SWEEP_SKILL_MATCHES_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def sweep_skill_matches() -> None:
    try:
        run_in_worker(_queue_due_matching)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Due skill matching not read, the database is unreachable (%s)", type(error).__name__
        )
        raise


@shared_task(name=MATCH_SKILLS_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def match_skills(account_id: str) -> None:
    identifier = UUID(account_id)
    try:
        _match_if_due(identifier)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Skills of account %s not matched, the database did not complete the work (%s)",
            identifier,
            type(error).__name__,
        )
        raise
    except Exception as error:
        broke = SkillMatchingBrokeError(type(error).__name__)
        raise broke.with_traceback(error.__traceback__) from None
