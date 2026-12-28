"""What a person sees of the emails to recruiters, and what they decide about them."""

from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db import recruiter_emails as emails
from applywell.db.connected_mailboxes import find_connected_mailbox
from applywell.db.connection import Database
from applywell.schemas.applications import WantedJob
from applywell.schemas.connected_mailbox import ConnectedMailbox
from applywell.schemas.recruiter_contact import RecruiterContact
from applywell.schemas.recruiter_emails import (
    EmailContent,
    EmailText,
    ListedEmail,
    MissingPart,
    RecruiterEmail,
)
from applywell.schemas.submission_states import SubmissionState
from applywell.services.applications import ApplicationView, view_application
from applywell.services.email_content import read_email_content

_WITH_THE_EMPLOYER: tuple[SubmissionState, ...] = ("sent", "by_hand")


@dataclass(frozen=True, slots=True)
class EmailView:
    application: ApplicationView
    mailbox: ConnectedMailbox | None = field(repr=False)
    email: RecruiterEmail | None = field(repr=False)
    content: EmailContent | None = field(default=None, repr=False)
    """What the recruiter would get now. None until it is written, or while a part is missing."""
    missing: MissingPart | None = None
    written_to_before: bool = False
    """Whether the same address got an email about another job."""

    @property
    def can_ask(self) -> bool:
        """An email speaks of an application that the employer has."""
        return may_write_about(self.application) and self.mailbox is not None


@dataclass(frozen=True, slots=True)
class EmailList:
    mailbox: ConnectedMailbox | None = field(repr=False)
    emails: tuple[ListedEmail, ...] = field(repr=False)


def may_write_about(application: ApplicationView) -> bool:
    return application.wanted.submission in _WITH_THE_EMPLOYER


async def list_emails(account_id: UUID, *, database: Database) -> EmailList:
    async with database.consistent_reads() as session:
        return EmailList(
            await find_connected_mailbox(session, account_id),
            await emails.list_recruiter_emails(session, account_id),
        )


async def read_email(job: WantedJob, *, database: Database) -> EmailView:
    async with database.consistent_reads() as session:
        application = await view_application(session, job)
        mailbox = await find_connected_mailbox(session, job.account_id)
        email = await emails.find_recruiter_email(session, job)
        if email is None or email.contact is None or email.text is None:
            return EmailView(application, mailbox, email)
        content = await read_email_content(session, job, email.contact, email.text)
        return EmailView(
            application,
            mailbox,
            email,
            content=None if isinstance(content, str) else content,
            missing=content if isinstance(content, str) else None,
            written_to_before=await emails.was_written_to(session, job),
        )


async def write_email(
    job: WantedJob, *, contact: RecruiterContact | None = None, database: Database
) -> bool:
    """False when there is nothing to write about, or one is on its way already."""
    async with database.unit_of_work() as session:
        return await emails.ask_for_recruiter_email(session, job, contact)


async def approve_email(job: WantedJob, *, seen: str, text: EmailText, database: Database) -> bool:
    """With the text as the person left it. False when anything else of it is not what they saw."""
    async with database.unit_of_work() as session:
        content = await _content(session, job)
        if content is None or content.key != seen:
            return False
        approved = content.model_copy(update={"text": text})
        return await emails.approve_recruiter_email(session, job, text, approved.key)


async def take_back_email(job: WantedJob, *, database: Database) -> bool:
    """False once its sending has begun."""
    async with database.unit_of_work() as session:
        return await emails.take_back_recruiter_email(session, job)


async def decline_email(job: WantedJob, *, database: Database) -> bool:
    async with database.unit_of_work() as session:
        return await emails.decline_recruiter_email(session, job)


async def settle_email(job: WantedJob, *, left: bool, database: Database) -> bool:
    async with database.unit_of_work() as session:
        return await emails.settle_unconfirmed_email(session, job, left=left)


async def _content(session: AsyncSession, job: WantedJob) -> EmailContent | None:
    email = await emails.find_recruiter_email(session, job)
    if email is None or email.contact is None or email.text is None:
        return None
    content = await read_email_content(session, job, email.contact, email.text)
    return None if isinstance(content, str) else content
