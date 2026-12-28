"""An application from the person's approval to what the employer's page said about it."""

from uuid import UUID

from pydantic import AwareDatetime, Field

from applywell.schemas.application_forms import ApplicationForm, FormModel
from applywell.schemas.applications import SettledQuestion
from applywell.schemas.job_boards import JobBoardAddress
from applywell.schemas.jobs import ExternalId
from applywell.schemas.profile import ConfirmedFact
from applywell.schemas.resume_document import ResumeDocument
from applywell.schemas.stored_resumes import ResumeFile
from applywell.schemas.tailoring import Tailoring


class SubmissionClaim(FormModel):
    submission_id: UUID
    account_id: UUID
    posting_id: UUID
    leased_until: AwareDatetime
    attempt: int = Field(ge=1)
    attended: bool
    """Whether the person finishes it on the page of the employer."""


class SubmissionBasis(FormModel):
    """All that goes into the page, as it was approved."""

    board: JobBoardAddress
    job_id: ExternalId
    form: ApplicationForm
    settled: tuple[SettledQuestion, ...] = Field(repr=False)
    facts: tuple[ConfirmedFact, ...] = Field(repr=False)
    resume: ResumeFile | None = Field(repr=False)
    email: str = Field(repr=False)
    tailoring: Tailoring | None = Field(repr=False)
    """Of the fitted resume, when the person chose it for this application."""
    written_resume: ResumeDocument | None = Field(default=None, repr=False)
    """What the file says, when it was written for this application."""


class SentAnswers(FormModel):
    """What the employer was asked to take, whatever becomes of the profile later."""

    form: ApplicationForm
    settled: tuple[SettledQuestion, ...] = Field(repr=False)
    facts: tuple[ConfirmedFact, ...] = Field(repr=False)
    """Those that the answers rest on, as they were."""
    resume_name: str | None = Field(repr=False)
    written_resume: ResumeDocument | None = Field(default=None, repr=False)
    """None when it was the file that the person had uploaded."""
    finished_by_hand: bool = False
    """The person may have changed it on the page of the employer before it was sent."""
