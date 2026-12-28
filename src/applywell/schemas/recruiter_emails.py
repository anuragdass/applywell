"""An email to the people who hire for a job, from looking for an address until it was sent."""

from typing import Annotated, Final, Literal, get_args
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field

from applywell.schemas.mail import HeaderText, refuse_line_breaks
from applywell.schemas.profile import ConfirmedFact
from applywell.schemas.recruiter_contact import RecruiterContact
from applywell.schemas.requirements import PostingRequirements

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
type EmailProblem = Literal["no_name", "ai_failed", "mailbox", "address_refused", "refused"]

EMAIL_STATES: Final[tuple[EmailState, ...]] = get_args(EmailState.__value__)
EMAIL_PROBLEMS: Final[tuple[EmailProblem, ...]] = get_args(EmailProblem.__value__)
# From then on it may have reached somebody, so no second one is written for the same job.
LEFT_STATES: Final[tuple[EmailState, ...]] = ("sending", "sent", "unconfirmed")
WRITTEN_STATES: Final[tuple[EmailState, ...]] = ("to_check", "approved", "not_sent", *LEFT_STATES)
FAILED_STATES: Final[tuple[EmailState, ...]] = ("not_written", "not_sent")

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


class EmailClaim(EmailModel):
    """The right to take the next step with one email."""

    account_id: UUID
    posting_id: UUID
    leased_until: AwareDatetime
    attempt: int = Field(ge=1)


class RecruiterEmail(EmailModel):
    state: EmailState
    contact: RecruiterContact | None = Field(default=None, repr=False)
    text: EmailText | None = Field(default=None, repr=False)
    by_agent: bool = False
    problem: EmailProblem | None = None
    ended_at: AwareDatetime | None = None
