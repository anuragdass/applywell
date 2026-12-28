"""Sends an approved email from the mailbox of the person, at most once."""

from dataclasses import dataclass, field
from typing import Final

from applywell.clients.personal_mail import MailboxSignInError, MailOutcome, PersonalMail
from applywell.config import Settings
from applywell.db.connected_mailboxes import find_connected_mailbox, find_sealed_password
from applywell.db.connection import Database
from applywell.db.email_sending import (
    begin_email,
    end_email,
    end_refused_email,
    is_still_approved,
    reopen_email,
    stop_approved_emails,
)
from applywell.db.recruiter_emails import end_email_claim, find_recruiter_email, put_back_email
from applywell.db.resumes import load_resume_file
from applywell.schemas.applications import WantedJob
from applywell.schemas.connected_mailbox import MailboxSignIn, SignInProblem
from applywell.schemas.recruiter_emails import EmailClaim, EmailContent, SendingPace
from applywell.schemas.stored_resumes import ResumeFile
from applywell.services.alert_planning import plan_alert
from applywell.services.email_content import outgoing_message, read_email_content
from applywell.services.fitted_resume import resume_file
from applywell.services.secret_storage import SecretNotReadableError, SecretStorage

# The laptop can be offline, or the mail server down. Anything else stays wrong until it is changed.
_MAY_PASS: Final[tuple[SignInProblem, ...]] = ("unknown_server", "no_answer")


@dataclass(frozen=True, slots=True)
class EmailTools:
    database: Database
    mail: PersonalMail
    secrets: SecretStorage
    settings: Settings


@dataclass(frozen=True, slots=True)
class _Approved:
    content: EmailContent = field(repr=False)
    mailbox: MailboxSignIn = field(repr=False)
    uploaded: ResumeFile | None = field(repr=False)


def sending_pace(settings: Settings) -> SendingPace:
    return SendingPace(
        per_day=settings.recruiter_emails_per_day, gap_seconds=settings.recruiter_email_gap_seconds
    )


async def send_recruiter_email(claim: EmailClaim, tools: EmailTools) -> None:
    try:
        approved = await _read_approved(claim, tools)
    except SecretNotReadableError:
        await _stop_all(claim, tools)
        return
    if approved is None:
        await _ask_again(claim, tools)
        return
    content = approved.content
    resume = approved.uploaded
    if content.written_resume:
        resume = await resume_file(content.written_resume)
    if resume is None:
        await _ask_again(claim, tools)
        return

    async def begin() -> bool:
        async with tools.database.unit_of_work() as session:
            return await begin_email(session, claim, content.key, pace=sending_pace(tools.settings))

    try:
        outcome = await tools.mail.send(
            approved.mailbox,
            content.sender_name,
            outgoing_message(content, resume),
            begin,
            timeout_seconds=tools.settings.recruiter_email_timeout_seconds,
        )
    except MailboxSignInError as error:
        await _after_no_sign_in(error.problem, claim, tools)
    else:
        await _record(outcome, claim, content.key, tools)


async def record_failed_sending(claim: EmailClaim, tools: EmailTools) -> None:
    """Changes nothing once the email may have left: that is no longer an attempt."""
    async with tools.database.unit_of_work() as session:
        if claim.attempt < tools.settings.recruiter_email_max_attempts:
            await put_back_email(session, claim, _retry_seconds(claim, tools), counts=True)
        elif await end_email_claim(session, claim, "not_sent", problem="no_answer"):
            await plan_alert(session, claim.account_id, tools.settings)


async def give_up_sending(claim: EmailClaim, tools: EmailTools) -> bool:
    """An attempt that ended together with its process was counted, but not recorded as failed."""
    if claim.attempt <= tools.settings.recruiter_email_max_attempts:
        return False
    await record_failed_sending(claim, tools)
    return True


async def _read_approved(claim: EmailClaim, tools: EmailTools) -> _Approved | None:
    """None when anything of it is not what was approved."""
    job = WantedJob(account_id=claim.account_id, posting_id=claim.posting_id)
    async with tools.database.consistent_reads() as session:
        email = await find_recruiter_email(session, job)
        mailbox = await find_connected_mailbox(session, job.account_id)
        sealed = await find_sealed_password(session, job.account_id)
        if email is None or email.contact is None or email.text is None:
            return None
        content = await read_email_content(session, job, email.contact, email.text)
        if isinstance(content, str) or mailbox is None or sealed is None:
            return None
        if not await is_still_approved(session, claim, content.key):
            return None
        uploaded = await load_resume_file(session, job.account_id)
    return _Approved(
        content,
        MailboxSignIn(
            address=mailbox.address,
            server=mailbox.server,
            app_password=tools.secrets.open(sealed, "mailbox", claim.account_id),
        ),
        uploaded,
    )


async def _ask_again(claim: EmailClaim, tools: EmailTools) -> None:
    async with tools.database.unit_of_work() as session:
        if await end_email_claim(session, claim, "to_check", by_agent=False):
            await plan_alert(session, claim.account_id, tools.settings)


async def _after_no_sign_in(problem: SignInProblem, claim: EmailClaim, tools: EmailTools) -> None:
    if problem in _MAY_PASS:
        await record_failed_sending(claim, tools)
    else:
        await _stop_all(claim, tools)


async def _stop_all(claim: EmailClaim, tools: EmailTools) -> None:
    async with tools.database.unit_of_work() as session:
        await stop_approved_emails(session, claim.account_id, "mailbox")
        await plan_alert(session, claim.account_id, tools.settings)


async def _record(outcome: MailOutcome, claim: EmailClaim, key: str, tools: EmailTools) -> None:
    settings = tools.settings
    async with tools.database.unit_of_work() as session:
        match outcome:
            case "sent":
                await end_email(session, claim, outcome)
                return
            case "not_begun":
                await put_back_email(
                    session, claim, settings.recruiter_email_gap_seconds, counts=False
                )
                return
            case "later" if claim.attempt < settings.recruiter_email_max_attempts:
                if await reopen_email(session, claim, key, _retry_seconds(claim, tools)):
                    return
            case "unconfirmed":
                await end_email(session, claim, outcome)
            case "address_refused":
                await end_refused_email(session, claim, outcome)
            case "later" | "refused":
                await end_refused_email(session, claim, "refused")
        await plan_alert(session, claim.account_id, settings)


def _retry_seconds(claim: EmailClaim, tools: EmailTools) -> float:
    return tools.settings.recruiter_email_retry_seconds * 2.0 ** (claim.attempt - 1)
