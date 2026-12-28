"""Takes an approved application to the page of the employer, and records what became of it."""

from dataclasses import dataclass

import httpx2
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.clients.browser import BrowserSessions
from applywell.clients.greenhouse import GreenhouseClient
from applywell.clients.greenhouse_page import FormNotThereError, GreenhousePage
from applywell.clients.job_feed import JobNotFoundError
from applywell.config import Settings
from applywell.db.application_forms import replace_form
from applywell.db.applications import prepare_anew
from applywell.db.connection import Database
from applywell.db.submissions import (
    begin_sending,
    end_sending,
    load_submission,
    put_back_submission,
    stop_submission,
)
from applywell.schemas.application_answers import Answered
from applywell.schemas.submission_states import Stop
from applywell.schemas.submissions import SentAnswers, SubmissionBasis, SubmissionClaim
from applywell.services.alert_planning import plan_alert
from applywell.services.application_answers.entries import entries_for, problems_that_matter


@dataclass(frozen=True, slots=True)
class SendingTools:
    database: Database
    browsers: BrowserSessions
    http: httpx2.AsyncClient
    settings: Settings


async def send_application(claim: SubmissionClaim, tools: SendingTools) -> None:
    async with tools.database.unit_of_work() as session:
        basis = await load_submission(session, claim)
    if basis is None:
        await put_back(claim, database=tools.database, settings=tools.settings)
        return
    try:
        if await _form_has_changed(claim, basis, tools):
            return
        await _fill_and_send(claim, basis, tools)
    except JobNotFoundError, FormNotThereError:
        await _stop(claim, Stop(reason="form_gone"), tools)


async def put_back(claim: SubmissionClaim, *, database: Database, settings: Settings) -> None:
    """Without counting an attempt: nothing went wrong with this application."""
    async with database.unit_of_work() as session:
        await put_back_submission(session, claim, settings.submission_retry_seconds, counts=False)


async def record_failed_attempt(
    claim: SubmissionClaim, *, database: Database, settings: Settings
) -> None:
    """Changes nothing once the application may have left: that is no longer an attempt."""
    async with database.unit_of_work() as session:
        if claim.attempt >= settings.submission_max_attempts:
            await _record_stop(session, claim, Stop(reason="page_failed"), settings)
        else:
            await put_back_submission(session, claim, settings.submission_retry_seconds)


async def stop_after_too_many_attempts(
    claim: SubmissionClaim, *, database: Database, settings: Settings
) -> bool:
    """An attempt that ended together with its process was counted, but not recorded as failed."""
    if claim.attempt <= settings.submission_max_attempts:
        return False
    async with database.unit_of_work() as session:
        await _record_stop(session, claim, Stop(reason="page_failed"), settings)
    return True


async def _form_has_changed(
    claim: SubmissionClaim, basis: SubmissionBasis, tools: SendingTools
) -> bool:
    """What was approved answers the form as it was, so another form is prepared anew."""
    client = GreenhouseClient(tools.http, tools.settings)
    form = await client.read_application_form(basis.board, basis.job_id)
    if form == basis.form:
        return False
    async with tools.database.unit_of_work() as session:
        await replace_form(session, claim.posting_id, form)
        await prepare_anew(session, claim.posting_id)
    return True


async def _fill_and_send(
    claim: SubmissionClaim, basis: SubmissionBasis, tools: SendingTools
) -> None:
    outcomes = [one.outcome for one in basis.settled]
    entries = entries_for(basis.form, outcomes, basis.facts, basis.resume)
    settings = tools.settings
    async with tools.browsers.session() as context:
        page = GreenhousePage(
            await context.new_page(),
            step_seconds=settings.application_page_step_seconds,
            load_seconds=settings.application_page_load_seconds,
        )
        await page.open(basis.board, basis.job_id)
        if problems := problems_that_matter(basis.form, await page.fill(entries)):
            await _stop(claim, Stop(reason="page_differs", problems=problems), tools)
            return
        await _send(claim, page, _what_is_sent(basis), tools)


async def _send(
    claim: SubmissionClaim, page: GreenhousePage, sent: SentAnswers, tools: SendingTools
) -> None:
    async def begin() -> bool:
        async with tools.database.unit_of_work() as session:
            return await begin_sending(
                session, claim, sent, per_day=tools.settings.applications_per_day
            )

    outcome = await page.send(begin)
    if outcome is None:
        await put_back(claim, database=tools.database, settings=tools.settings)
        return
    async with tools.database.unit_of_work() as session:
        if isinstance(outcome, Stop):
            # Of these two, the one that fits how far it came changes something.
            await _record_stop(session, claim, outcome, tools.settings)
        if await end_sending(session, claim, outcome) and outcome != "sent":
            await plan_alert(session, claim.account_id, tools.settings)


async def _stop(claim: SubmissionClaim, stop: Stop, tools: SendingTools) -> None:
    async with tools.database.unit_of_work() as session:
        await _record_stop(session, claim, stop, tools.settings)


async def _record_stop(
    session: AsyncSession, claim: SubmissionClaim, stop: Stop, settings: Settings
) -> None:
    if await stop_submission(session, claim, stop):
        await plan_alert(session, claim.account_id, settings)


def _what_is_sent(basis: SubmissionBasis) -> SentAnswers:
    answered = [one.outcome for one in basis.settled if isinstance(one.outcome, Answered)]
    cited = {fact_id for answer in answered for fact_id in answer.fact_ids}
    return SentAnswers(
        form=basis.form,
        settled=basis.settled,
        facts=tuple(fact for fact in basis.facts if fact.id in cited),
        resume_name=basis.resume.file_name if basis.resume else None,
    )
