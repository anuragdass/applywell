"""An email to the people who hire for a job, from looking for an address until it was sent."""

import hashlib
from typing import Annotated, Final, Literal, get_args
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field

from applywell.schemas.mail import HeaderText, refuse_line_breaks
from applywell.schemas.profile import ConfirmedFact
from applywell.schemas.recruiter_contact import RecruiterContact
from applywell.schemas.requirements import PostingRequirements
from applywell.schemas.resume_document import ResumeDocument

type EmailState = Literal[
    "preparing",
    "no_contact",
    "not_written",
    "to_check",
    "approved",
    "sending",
    "sent",
    "unconfirmed",
    "not_sent",
    "not_wanted",
]
type EmailProblem = Literal[
    "no_name",
    "no_resume",
    "lookup_failed",
    "ai_failed",
    "mailbox",
    "no_answer",
    "address_refused",
    "refused",
]
type MissingPart = Literal["mailbox", "no_name", "no_resume"]
"""What an email cannot be sent without."""
type SendingEnd = Literal["sent", "unconfirmed"]

EMAIL_STATES: Final[tuple[EmailState, ...]] = get_args(EmailState.__value__)
EMAIL_PROBLEMS: Final[tuple[EmailProblem, ...]] = get_args(EmailProblem.__value__)
# From then on it may have reached somebody, so no second one is written for the same job.
LEFT_STATES: Final[tuple[EmailState, ...]] = ("sending", "sent", "unconfirmed")
WRITTEN_STATES: Final[tuple[EmailState, ...]] = ("to_check", "approved", "not_sent", *LEFT_STATES)
# Those that wait for the person, who alone can say how they go on.
WAITING_STATES: Final[tuple[EmailState, ...]] = ("to_check", "not_sent", "unconfirmed")
# Those that the person can have written anew, to another address too.
OPEN_STATES: Final[tuple[EmailState, ...]] = (
    "no_contact",
    "not_written",
    "to_check",
    "not_sent",
    "not_wanted",
)

SUBJECT_MAX_LENGTH: Final = 400
BODY_MAX_LENGTH: Final = 5000


def _refuse_control_characters(value: str) -> str:
    for line in value.split("\n"):
        refuse_line_breaks(line.replace("\t", " "))
    return value


class EmailModel(BaseModel):
    model_config = ConfigDict(
        from_attributes=True, frozen=True, extra="forbid", hide_input_in_errors=True
    )


class EmailText(EmailModel):
    subject: HeaderText = Field(min_length=1, max_length=SUBJECT_MAX_LENGTH, repr=False)
    body: Annotated[str, AfterValidator(_refuse_control_characters)] = Field(
        min_length=1, max_length=BODY_MAX_LENGTH, repr=False
    )


class LetterBasis(EmailModel):
    """All that an email is written from, as it was at one moment."""

    title: str
    company: str | None
    asked: PostingRequirements | None
    facts: tuple[ConfirmedFact, ...] = Field(repr=False)


class EmailBasis(LetterBasis):
    """The same with what the search for an address needs."""

    description: str
    contact: RecruiterContact | None = Field(repr=False)
    """None while it is not known whom to write to."""


class EmailContent(EmailModel):
    """All that would reach the recruiter, as it is at one moment."""

    sender_name: str = Field(repr=False)
    sender_address: str = Field(repr=False)
    contact: RecruiterContact = Field(repr=False)
    text: EmailText = Field(repr=False)
    note: str = Field(repr=False)
    """Stands below the text, whatever the person changes in it."""
    resume_name: str = Field(repr=False)
    resume_hash: str | None = Field(repr=False)
    """Of the uploaded file. None when a resume was written for this job."""
    written_resume: ResumeDocument | None = Field(default=None, repr=False)

    @property
    def key(self) -> str:
        """Another one as soon as anything of it changes."""
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


class EmailClaim(EmailModel):
    """The right to take the next step with one email."""

    account_id: UUID
    posting_id: UUID
    leased_until: AwareDatetime
    attempt: int = Field(ge=1)


class SendingPace(EmailModel):
    """Far below what a mail provider allows, so that the mailbox keeps its good name."""

    per_day: int
    gap_seconds: float


class RecruiterEmail(EmailModel):
    state: EmailState
    contact: RecruiterContact | None = Field(default=None, repr=False)
    text: EmailText | None = Field(default=None, repr=False)
    by_agent: bool = False
    problem: EmailProblem | None = None
    ended_at: AwareDatetime | None = None


class ListedEmail(EmailModel):
    """One email among all of a person, with the job it is about."""

    posting_id: UUID
    title: str
    company: str | None
    state: EmailState
    address: str | None = Field(repr=False)
    ended_at: AwareDatetime | None
