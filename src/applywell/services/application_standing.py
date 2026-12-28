"""Where an application stands for the person."""

from collections.abc import Mapping
from enum import StrEnum
from typing import Final

from applywell.schemas.application_forms import PLATFORMS_TO_APPLY_ON
from applywell.schemas.applications import ApplicationState, WantedApplication
from applywell.schemas.submission_states import BEGUN_STATES, SubmissionState


class Standing(StrEnum):
    NEEDS_YOU = "needs-you"
    STOPPED = "stopped"
    UNCONFIRMED = "unconfirmed"
    READY = "ready"
    PREPARING = "preparing"
    SENDING = "sending"
    SENT = "sent"
    STUCK = "stuck"
    CLOSED = "closed"


_NOT_READY: Final[Mapping[ApplicationState, Standing]] = {
    "needs_you": Standing.NEEDS_YOU,
    "preparing": Standing.PREPARING,
    "cannot_continue": Standing.STUCK,
}
_BEGUN: Final[Mapping[SubmissionState, Standing]] = {
    "sending": Standing.SENDING,
    "sent": Standing.SENT,
    "unconfirmed": Standing.UNCONFIRMED,
    "by_hand": Standing.SENT,
}


def standing_of(application: WantedApplication) -> Standing:
    """What was sent stays sent, also when the job closes."""
    if application.submission in BEGUN_STATES:
        return _BEGUN[application.submission]
    if not application.still_open:
        return Standing.CLOSED
    if application.state is None:
        readable = application.platform in PLATFORMS_TO_APPLY_ON
        return Standing.PREPARING if readable else Standing.STUCK
    if application.state == "ready":
        return _standing_of_ready(application.submission)
    return _NOT_READY[application.state]


def _standing_of_ready(submission: SubmissionState | None) -> Standing:
    match submission:
        case "approved":
            return Standing.SENDING
        case "stopped":
            return Standing.STOPPED
        case _:
            return Standing.READY
