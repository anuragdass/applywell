"""Finds an address and writes the email about one job, and records what became of it."""

import logging
from dataclasses import dataclass, field
from datetime import date

import httpx2

from applywell.clients.hunter import LookupLaterError, LookupRefusedError
from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.recruiter_emails import (
    approve_recruiter_email,
    end_without_email,
    keep_contact,
    keep_email_text,
    load_email_basis,
    may_send_by_itself,
    put_back_email,
)
from applywell.schemas.applications import WantedJob
from applywell.schemas.recruiter_contact import RecruiterContact
from applywell.schemas.recruiter_emails import EmailClaim, EmailProblem, EmailText
from applywell.services.alert_planning import plan_alert
from applywell.services.email_content import read_email_content
from applywell.services.preparation_waits import (
    PREPARATION_PROBLEMS,
    PreparationProblem,
    blames_the_work,
    seconds_after_failure,
    seconds_until_the_ai_serves,
)
from applywell.services.recruiter_contacts import find_contact
from applywell.services.recruiter_letter import write_letter
from applywell.services.resume_document import NoNameError

logger = logging.getLogger(__name__)

type EmailPreparationProblem = PreparationProblem | LookupLaterError

EMAIL_PREPARATION_PROBLEMS = (*PREPARATION_PROBLEMS, LookupLaterError)


@dataclass(frozen=True, slots=True)
class _Letter:
    contact: RecruiterContact = field(repr=False)
    text: EmailText = field(repr=False)
    is_read_first: bool


async def prepare_recruiter_email(
    claim: EmailClaim,
    *,
    today: date,
    database: Database,
    http: httpx2.AsyncClient,
    settings: Settings,
) -> None:
    async with database.consistent_reads() as session:
        basis = await load_email_basis(session, claim)
    contact = basis.contact
    if contact is None:
        try:
            contact = await find_contact(basis, database=database, http=http, settings=settings)
        except LookupRefusedError as error:
            logger.error("The lookup of addresses does not work: %s", error)
            await _end(claim, "lookup_failed", database)
            return
        if contact is None:
            await _end(claim, None, database)
            return
        async with database.unit_of_work() as session:
            await keep_contact(session, claim, contact)
    try:
        async with database.unit_of_work() as session:
            job = WantedJob(account_id=claim.account_id, posting_id=claim.posting_id)
            by_itself = await may_send_by_itself(session, job)
        text = await write_letter(
            basis, contact, is_read_first=not by_itself, today=today, settings=settings
        )
    except NoNameError:
        await _end(claim, "no_name", database)
        return
    letter = _Letter(contact, text, is_read_first=not by_itself)
    await _finish(claim, letter, database=database, settings=settings)


async def put_back_email_after(
    error: EmailPreparationProblem, claim: EmailClaim, *, database: Database, settings: Settings
) -> None:
    if isinstance(error, LookupLaterError):
        await _count_failure(claim, "lookup_failed", database=database, settings=settings)
        return
    if blames_the_work(error):
        await record_failed_email(claim, database=database, settings=settings)
        return
    delay = seconds_until_the_ai_serves(error, settings)
    async with database.unit_of_work() as session:
        await put_back_email(session, claim, delay, counts=False)


async def record_failed_email(claim: EmailClaim, *, database: Database, settings: Settings) -> None:
    await _count_failure(claim, "ai_failed", database=database, settings=settings)


async def give_up_on_email(claim: EmailClaim, *, database: Database, settings: Settings) -> bool:
    """An attempt that ended together with its process was counted, but not recorded as failed."""
    if claim.attempt <= settings.application_max_attempts:
        return False
    await _end(claim, "ai_failed", database)
    return True


async def _finish(
    claim: EmailClaim, letter: _Letter, *, database: Database, settings: Settings
) -> None:
    job = WantedJob(account_id=claim.account_id, posting_id=claim.posting_id)
    async with database.unit_of_work() as session:
        by_itself = not letter.is_read_first and await may_send_by_itself(session, job)
        content = await read_email_content(session, job, letter.contact, letter.text)
        if content in ("no_name", "no_resume"):
            await end_without_email(session, claim, content)
            return
        if not await keep_email_text(session, claim, letter.text):
            return
        if by_itself and not isinstance(content, str):
            await approve_recruiter_email(session, job, letter.text, content.key, by_agent=True)
        else:
            await plan_alert(session, claim.account_id, settings)


async def _count_failure(
    claim: EmailClaim, problem: EmailProblem, *, database: Database, settings: Settings
) -> None:
    async with database.unit_of_work() as session:
        if claim.attempt >= settings.application_max_attempts:
            await end_without_email(session, claim, problem)
        else:
            delay = seconds_after_failure(claim.attempt, settings)
            await put_back_email(session, claim, delay, counts=True)


async def _end(claim: EmailClaim, problem: EmailProblem | None, database: Database) -> None:
    async with database.unit_of_work() as session:
        await end_without_email(session, claim, problem)
