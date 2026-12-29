"""Which resume goes with an application: the uploaded one, unless the person chose a fitted one."""

import hashlib
from collections.abc import Collection
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.applications import change_answers, find_application
from applywell.db.connection import Database
from applywell.db.fitted_resumes import forget_fitted_resume, write_fitted_resume
from applywell.db.profile_facts import list_confirmed_facts
from applywell.db.submission_guard import has_begun
from applywell.schemas.applications import StoredApplication, WantedJob
from applywell.schemas.fitted_resumes import FittedResume
from applywell.schemas.profile import ConfirmedFact
from applywell.schemas.resume_document import ResumeDocument
from applywell.schemas.tailoring import Tailoring
from applywell.services.application_standing import can_be_changed
from applywell.services.applications import (
    ApplicationNotFoundError,
    ApplicationView,
    view_application,
)
from applywell.services.fitted_resume import fitted_document


@dataclass(frozen=True, slots=True)
class FittedView:
    application: ApplicationView
    facts: tuple[ConfirmedFact, ...] = field(repr=False)
    document: ResumeDocument | None = field(repr=False)
    """What was sent, or would be. None when no resume is written for this job."""


def resume_version(view: ApplicationView) -> str:
    """Another one as soon as the fitted resume or its changes differ. Empty when there is none
    that can be chosen."""
    if view.fitted is None or not view.fitted_is_current or not can_be_changed(view.wanted):
        return ""
    return hashlib.sha256(view.fitted.model_dump_json().encode()).hexdigest()[:32]


async def read_fitted_resume(job: WantedJob, email: str, *, database: Database) -> FittedView:
    async with database.consistent_reads() as session:
        view = await view_application(session, job)
        facts = await list_confirmed_facts(session, job.account_id)
    fitted = view.fitted
    if fitted and fitted.tailoring and view.fitted_is_current:
        return FittedView(view, facts, fitted_document(email, facts, fitted.tailoring))
    return FittedView(view, facts, view.written_resume)


async def ask_for_fitted_resume(job: WantedJob, *, database: Database) -> bool:
    """False when this application has no use for one."""
    async with database.unit_of_work() as session:
        stored = await _unsent(session, job)
        if stored is None or not (await view_application(session, job)).can_fit_the_resume:
            return False
        await write_fitted_resume(session, stored.application_id, FittedResume(state="asked"))
        await change_answers(session, job, stored.application_id, (), "preparing")
        return True


async def use_fitted_resume(
    job: WantedJob, *, seen: str, reworded: Collection[int], database: Database
) -> bool:
    """With the new words of the points whose places are named, and the person's own elsewhere.
    False when it is not what the person saw any more."""
    async with database.unit_of_work() as session:
        stored = await _unsent(session, job)
        if stored is None or stored.fitted is None or stored.fitted.tailoring is None:
            return False
        if not seen or resume_version(await view_application(session, job)) != seen:
            return False
        chosen = stored.fitted.model_copy(
            update={
                "state": "in_use",
                "tailoring": _with_chosen_words(stored.fitted.tailoring, reworded),
            }
        )
        await write_fitted_resume(session, stored.application_id, chosen)
        await change_answers(session, job, stored.application_id, (), stored.state)
        return True


async def use_uploaded_resume(job: WantedJob, *, database: Database) -> bool:
    async with database.unit_of_work() as session:
        stored = await _unsent(session, job)
        if stored is None or stored.fitted is None:
            return False
        # Otherwise the uploaded one was to be sent anyway, and an approval of that still holds.
        if stored.fitted.state in ("asked", "in_use"):
            await change_answers(session, job, stored.application_id, (), stored.state)
        await forget_fitted_resume(session, job.account_id, stored.application_id)
        return True


def _with_chosen_words(tailoring: Tailoring, reworded: Collection[int]) -> Tailoring:
    chosen = tuple(
        one.model_copy(update={"wanted": place in reworded})
        for place, one in enumerate(tailoring.rewordings)
    )
    return tailoring.model_copy(update={"rewordings": chosen})


async def _unsent(session: AsyncSession, job: WantedJob) -> StoredApplication | None:
    """Held until the end of the transaction. None once it is being sent."""
    stored = await find_application(session, job, to_change=True)
    if stored is None:
        raise ApplicationNotFoundError
    return None if await has_begun(session, job.account_id, job.posting_id) else stored
