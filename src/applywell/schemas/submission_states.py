"""How far the sending of an application has come."""

from typing import Final, Literal, get_args

from applywell.schemas.application_forms import FormModel
from applywell.schemas.form_entries import EntryProblem

type SubmissionState = Literal["approved", "stopped", "sending", "sent", "unconfirmed", "by_hand"]
type SendingOutcome = Literal["sent", "unconfirmed"]
type StopReason = Literal[
    "page_differs",
    "form_gone",
    "page_failed",
    "no_reaction",
    "security_code",
    "captcha",
    "answers_refused",
    "file_refused",
    "refused",
    "not_arrived",
    "not_finished",
]

SUBMISSION_STATES: Final[tuple[SubmissionState, ...]] = get_args(SubmissionState.__value__)
# From the click on, for good, unless the page itself or the person says that nothing arrived.
SENT_OUT_STATES: Final[tuple[SubmissionState, ...]] = ("sending", "sent", "unconfirmed")
# The person can also have applied without this application.
BEGUN_STATES: Final[tuple[SubmissionState, ...]] = (*SENT_OUT_STATES, "by_hand")


class Stop(FormModel):
    """Why nothing was sent, for certain, and what the person can do about it."""

    reason: StopReason
    problems: tuple[EntryProblem, ...] = ()
