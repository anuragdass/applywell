"""Takes an approved application to the page of the employer, and records what became of it."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Final

import httpx2
from playwright.async_api import Page
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.clients.application_page import ApplicationPage, FormNotThereError
from applywell.clients.ashby_page import AshbyPage
from applywell.clients.browser import BrowserSessions
from applywell.clients.greenhouse_page import GreenhousePage
from applywell.clients.job_feed import JobNotFoundError
from applywell.clients.lever_page import LeverPage
from applywell.config import Settings
from applywell.db.application_forms import replace_form
from applywell.db.applications import prepare_anew, record_news
from applywell.db.connection import Database
from applywell.db.submissions import (
    begin_sending,
    end_sending,
    load_submission,
    put_back_submission,
    stop_submission,
)
from applywell.schemas.application_answers import Answered
from applywell.schemas.application_forms import ApplicationForm
from applywell.schemas.form_entries import EntryProblem
from applywell.schemas.jobs import Platform
from applywell.schemas.submission_states import SendingOutcome, Stop
from applywell.schemas.submissions import SentAnswers, SubmissionBasis, SubmissionClaim
from applywell.services.alert_planning import plan_alert
from applywell.services.application_answers.entries import entries_for, problems_that_matter
from applywell.services.fitted_resume import fitted_document, resume_file
from applywell.services.form_reading import read_form

_PAGES: Final[Mapping[Platform, type[ApplicationPage]]] = {
    "ashby": AshbyPage,
    "greenhouse": GreenhousePage,
    "lever": LeverPage,
}


@dataclass(frozen=True, slots=True)
class SendingTools:
    database: Database
    browsers: BrowserSessions
    http: httpx2.AsyncClient
    redis: Redis
    settings: Settings


@dataclass(frozen=True, slots=True)
class FilledPage:
    page: Page
    form: ApplicationPage
    problems: tuple[EntryProblem, ...] = field(repr=False)
    begin: Callable[[], Awaitable[bool]] = field(repr=False)
    """To be asked right before the application leaves the browser."""
    must_end_at: float
    """By the clock of the event loop, with time left for an answer of the employer."""


type Outcome = SendingOutcome | Stop | None
type Finish = Callable[[FilledPage], Awaitable[Outcome]]


async def send_application(claim: SubmissionClaim, tools: SendingTools) -> None:
    await take_to_the_employer(claim, tools, _press_the_button)


async def _press_the_button(filled: FilledPage) -> Outcome:
    if filled.problems:
        return Stop(reason="page_differs", problems=filled.problems)
    return await filled.form.send(filled.begin)


async def take_to_the_employer(claim: SubmissionClaim, tools: SendingTools, finish: Finish) -> None:
    """Opens the page and fills it in, and records what `finish` makes of it."""
    async with tools.database.unit_of_work() as session:
        basis = await load_submission(session, claim)
    if basis is None:
        await put_back(claim, database=tools.database, settings=tools.settings)
        return
    try:
        if await _form_has_changed(claim, basis, tools):
            return
        basis = await _with_the_fitted_resume(basis)
        # Only Chromium can show the page to a person.
        async with tools.browsers.session("chromium" if claim.attended else None) as context:
            must_end_at = asyncio.get_running_loop().time() + tools.settings.live_view_open_seconds
            filled = await _filled(await context.new_page(), claim, basis, tools, must_end_at)
            await _record(claim, await finish(filled), tools)
    except JobNotFoundError, FormNotThereError:
        await _record(claim, Stop(reason="form_gone"), tools)


async def _with_the_fitted_resume(basis: SubmissionBasis) -> SubmissionBasis:
    if basis.tailoring is None or basis.resume is None:
        return basis
    document = fitted_document(basis.email, basis.facts, basis.tailoring)
    return basis.model_copy(
        update={"resume": await resume_file(document), "written_resume": document}
    )


async def put_back(claim: SubmissionClaim, *, database: Database, settings: Settings) -> None:
    """Without counting an attempt: nothing went wrong with this application. For one that is
    attended it is over, since nobody sits there until the next attempt."""
    async with database.unit_of_work() as session:
        if claim.attended:
            await _record_stop(session, claim, Stop(reason="not_finished"), settings)
        else:
            await put_back_submission(
                session, claim, settings.submission_retry_seconds, counts=False
            )


async def record_failed_attempt(
    claim: SubmissionClaim, *, database: Database, settings: Settings
) -> None:
    """Changes nothing once the application may have left: that is no longer an attempt."""
    async with database.unit_of_work() as session:
        if claim.attended or claim.attempt >= settings.submission_max_attempts:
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
    form = await read_form(basis.board, basis.job_id, http=tools.http, settings=tools.settings)
    if form == basis.form:
        return False
    async with tools.database.unit_of_work() as session:
        await replace_form(session, claim.posting_id, form)
        await prepare_anew(session, claim.posting_id, _changed_questions(basis.form, form))
    return True


def _changed_questions(before: ApplicationForm, now: ApplicationForm) -> set[str]:
    asked = {question.id: question for question in before.questions}
    return {question.id for question in now.questions if asked.get(question.id) != question}


async def _filled(
    page: Page,
    claim: SubmissionClaim,
    basis: SubmissionBasis,
    tools: SendingTools,
    must_end_at: float,
) -> FilledPage:
    settings = tools.settings
    form = _PAGES[basis.board.platform](
        page,
        step_seconds=settings.application_page_step_seconds,
        load_seconds=settings.application_page_load_seconds,
    )
    outcomes = [one.outcome for one in basis.settled]
    await form.open(basis.board, basis.job_id)
    problems = await form.fill(entries_for(basis.form, outcomes, basis.facts, basis.resume))
    sent = _what_is_sent(claim, basis)

    async def begin() -> bool:
        async with tools.database.unit_of_work() as session:
            return await begin_sending(session, claim, sent, per_day=settings.applications_per_day)

    return FilledPage(
        page,
        form,
        problems_that_matter(basis.form, problems),
        begin,
        must_end_at,
    )


async def _record(claim: SubmissionClaim, outcome: Outcome, tools: SendingTools) -> None:
    if outcome is None:
        await put_back(claim, database=tools.database, settings=tools.settings)
        return
    async with tools.database.unit_of_work() as session:
        if isinstance(outcome, Stop):
            # Of these two, the one that fits how far it came changes something.
            await _record_stop(session, claim, outcome, tools.settings)
        if await end_sending(session, claim, outcome) and outcome != "sent":
            await _tell_the_absent(session, claim, tools.settings)


async def _record_stop(
    session: AsyncSession, claim: SubmissionClaim, stop: Stop, settings: Settings
) -> None:
    if await stop_submission(session, claim, stop):
        await _tell_the_absent(session, claim, settings)


async def _tell_the_absent(
    session: AsyncSession, claim: SubmissionClaim, settings: Settings
) -> None:
    if not claim.attended:
        await plan_alert(session, claim.account_id, settings)
        await record_news(session, claim.account_id, [claim.posting_id])


def _what_is_sent(claim: SubmissionClaim, basis: SubmissionBasis) -> SentAnswers:
    answered = [one.outcome for one in basis.settled if isinstance(one.outcome, Answered)]
    cited = {fact_id for answer in answered for fact_id in answer.fact_ids}
    return SentAnswers(
        form=basis.form,
        settled=basis.settled,
        facts=tuple(fact for fact in basis.facts if fact.id in cited),
        resume_name=basis.resume.file_name if basis.resume else None,
        written_resume=basis.written_resume,
        finished_by_hand=claim.attended,
    )
