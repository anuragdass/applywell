"""Where an application stands for the person."""

from collections.abc import Mapping
from enum import StrEnum
from typing import Final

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
    if application.by_hand_only:
        return Standing.STUCK
    if application.state is None:
        return Standing.PREPARING
    if application.state == "ready":
        return _standing_of_ready(application)
    return _NOT_READY[application.state]


def can_be_changed(application: WantedApplication) -> bool:
    return application.submission not in BEGUN_STATES and standing_of(application) not in (
        Standing.STUCK,
        Standing.CLOSED,
    )


def last_known_standing(application: WantedApplication) -> Standing:
    """What the person was told of it, also while its answers are looked at again."""
    return standing_of(application.model_copy(update={"is_outdated": False}))


def _standing_of_ready(application: WantedApplication) -> Standing:
    """Nothing can be sent while its answers have to be looked at again."""
    if application.is_outdated:
        return Standing.PREPARING
    match application.submission:
        case "approved":
            return Standing.SENDING
        case "stopped":
            return Standing.STOPPED
        case _:
            return Standing.READY
