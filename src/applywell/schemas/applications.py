from datetime import date
from typing import Final, Literal, get_args
from uuid import UUID

from pydantic import AwareDatetime, Field

from applywell.schemas.application_answers import GivenAnswer, QuestionOutcome
from applywell.schemas.application_forms import ApplicationForm, FormModel
from applywell.schemas.fitted_resumes import FittedResume
from applywell.schemas.profile import ConfirmedFact
from applywell.schemas.requirements import PostingRequirements
from applywell.schemas.resumes import ResumeFormat
from applywell.schemas.submission_states import Stop, SubmissionState

type ApplicationState = Literal["preparing", "needs_you", "ready", "cannot_continue"]

APPLICATION_STATES: Final[tuple[ApplicationState, ...]] = get_args(ApplicationState.__value__)


class WantedJob(FormModel):
    account_id: UUID
    posting_id: UUID


class ApplicationClaim(FormModel):
    application_id: UUID
    account_id: UUID
    posting_id: UUID
    leased_until: AwareDatetime
    attempt: int = Field(ge=1)


class SettledQuestion(FormModel):
    outcome: QuestionOutcome
    facts_key: str
    counts_until: date | None = None
    """The last day of an answer of the person that can change by itself."""


class ApplicationBasis(FormModel):
    """All that the answers of one application rest on, as it was at one moment."""

    basis_key: str
    form: ApplicationForm
    company: str | None
    locations: tuple[str, ...]
    email: str = Field(repr=False)
    resume_format: ResumeFormat | None
    facts: tuple[ConfirmedFact, ...] = Field(repr=False)
    settled: tuple[SettledQuestion, ...] = Field(repr=False)
    given: tuple[GivenAnswer, ...] = Field(repr=False)
    title: str
    asked: PostingRequirements | None
    """None while the posting has not been read."""
    fitted: FittedResume | None = Field(repr=False)


class StoredApplication(FormModel):
    """An application as it stands, with the job it is for."""

    application_id: UUID
    state: ApplicationState
    form: ApplicationForm
    company: str | None
    locations: tuple[str, ...]
    email: str = Field(repr=False)
    settled: tuple[SettledQuestion, ...] = Field(repr=False)
    fitted: FittedResume | None = Field(default=None, repr=False)


class WantedApplication(FormModel):
    """A job the person said yes to, however far its application has come."""

    posting_id: UUID
    title: str
    company: str | None
    places: tuple[str, ...]
    url: str
    still_open: bool
    by_hand_only: bool = False
    """Whether the employer lets nobody but the person fill in its form."""
    state: ApplicationState | None
    """None until its form is read."""
    open_questions: int = Field(ge=0)
    is_outdated: bool = False
    """Whether what a ready application rests on, such as the profile, has changed since."""
    approval_ended: bool = False
    """Whether the person had approved it, before its answers were looked at again."""
    held_back: bool = False
    """Whether it waits for the person, also while autopilot is on."""
    submission: SubmissionState | None = None
    """None until the person approves the application."""
    stop: Stop | None = None
    ended_at: AwareDatetime | None = None
    news_at: AwareDatetime | None = Field(default=None, exclude=True)
    """When it last had something to tell the person. None when it never had. Not shown, so another
    time makes no other version of what the person sees."""
    attended: bool = False
    """Whether the person chose to finish it on the page of the employer."""
    chosen_by_agent: bool = False
    approved_by_agent: bool = False
