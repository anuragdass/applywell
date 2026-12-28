"""Puts together what a recruiter would get: who writes, the text and the resume with it."""

from collections.abc import Mapping
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.connected_mailboxes import find_connected_mailbox
from applywell.db.profile_facts import list_confirmed_facts
from applywell.db.resumes import find_resume_hash, find_resume_summary
from applywell.db.submissions import find_what_was_sent
from applywell.schemas.applications import WantedJob
from applywell.schemas.mail import Attachment, OutgoingMessage
from applywell.schemas.profile import FullName
from applywell.schemas.recruiter_contact import ContactSource, RecruiterContact
from applywell.schemas.recruiter_emails import EmailContent, EmailText, MissingPart
from applywell.schemas.stored_resumes import ResumeFile
from applywell.services.fitted_resume import resume_file_name

_WHERE_FOUND: Final[Mapping[ContactSource, str]] = {
    "post": "Your address is in the job post. ",
    "lookup": "Your address is on a public web page. ",
    "person": "",
}
_A_NO_IS_ENOUGH: Final = "If you would rather not hear from me again, a short reply is enough."


def closing_note(contact: RecruiterContact) -> str:
    """Stands at the end of every email, whatever the person changes in it."""
    return f"{_WHERE_FOUND[contact.source]}{_A_NO_IS_ENOUGH}"


async def read_email_content(
    session: AsyncSession, job: WantedJob, contact: RecruiterContact, text: EmailText
) -> EmailContent | MissingPart:
    """With the resume that went to the employer, or else the uploaded one."""
    mailbox = await find_connected_mailbox(session, job.account_id)
    if mailbox is None:
        return "mailbox"
    facts = await list_confirmed_facts(session, job.account_id)
    name = next((fact.value.name for fact in facts if isinstance(fact.value, FullName)), None)
    if name is None:
        return "no_name"
    sent = await find_what_was_sent(session, job)
    written = sent.written_resume if sent else None
    uploaded = None if written else await find_resume_summary(session, job.account_id)
    if written is None and uploaded is None:
        return "no_resume"
    return EmailContent.model_validate(
        {
            "sender_name": name,
            "sender_address": mailbox.address,
            "contact": contact,
            "text": text,
            "note": closing_note(contact),
            "resume_name": resume_file_name(written)
            if written
            else uploaded and uploaded.file_name,
            "resume_hash": None if written else await find_resume_hash(session, job.account_id),
            "written_resume": written,
        }
    )


def outgoing_message(content: EmailContent, resume: ResumeFile) -> OutgoingMessage:
    return OutgoingMessage(
        recipient=content.contact.address,
        subject=content.text.subject,
        text=f"{content.text.body}\n\n{content.note}",
        attachment=Attachment(
            file_name=content.resume_name, media_type=resume.media_type, content=resume.content
        ),
    )
