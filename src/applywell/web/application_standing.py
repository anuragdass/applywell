"""Where an application stands for the person, and what such a group is called."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final

from applywell import PRODUCT_NAME
from applywell.schemas.applications import ApplicationState, WantedApplication
from applywell.schemas.submission_states import BEGUN_STATES, SubmissionState

_PUBLISHES_ITS_QUESTIONS: Final = "greenhouse"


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


@dataclass(frozen=True)
class GroupWords:
    heading: str
    lead: str


@dataclass(frozen=True)
class Waiting:
    """What the person is asked for next."""

    sentence: str
    button: str


@dataclass(frozen=True)
class Surroundings:
    """What the words about an application depend on besides the application."""

    now: datetime
    per_day: int


GROUPS: Final[Mapping[Standing, GroupWords]] = {
    Standing.NEEDS_YOU: GroupWords(
        "Needs your answers",
        f"{PRODUCT_NAME} asks what your profile does not say, and what only you can decide.",
    ),
    Standing.STOPPED: GroupWords(
        "Could not be sent",
        "The employers have not received these applications. Each one says what happened.",
    ),
    Standing.UNCONFIRMED: GroupWords(
        "Check whether it arrived",
        "The employer's page did not say what became of these. They are not sent again.",
    ),
    Standing.READY: GroupWords(
        "Waiting for your approval",
        "Every question has an answer. Nothing is sent before you have approved it.",
    ),
    Standing.PREPARING: GroupWords(
        "Being prepared",
        "There is nothing for you to do. You are asked here if something is missing.",
    ),
    Standing.SENDING: GroupWords(
        "Being sent",
        "They are sent one after another, and none while the agent is paused.",
    ),
    Standing.SENT: GroupWords("Sent", "The jobs you have applied for."),
    Standing.STUCK: GroupWords(
        "You have to apply yourself",
        f"{PRODUCT_NAME} cannot fill in the forms of these jobs. The job's own page has the form.",
    ),
    Standing.CLOSED: GroupWords("No longer open", "These jobs closed before you applied."),
}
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
_WAITING: Final[Mapping[Standing, tuple[str, str, str]]] = {
    Standing.NEEDS_YOU: (
        "1 application needs your answers.",
        "applications need your answers.",
        "Answer now",
    ),
    Standing.STOPPED: (
        "1 application could not be sent.",
        "applications could not be sent.",
        "See what happened",
    ),
    Standing.UNCONFIRMED: (
        "1 application may not have arrived.",
        "applications may not have arrived.",
        "Check now",
    ),
    Standing.READY: (
        "1 application waits for your approval.",
        "applications wait for your approval.",
        "Read and approve",
    ),
}


def standing_of(application: WantedApplication) -> Standing:
    """What was sent stays sent, also when the job closes."""
    if application.submission in BEGUN_STATES:
        return _BEGUN[application.submission]
    if not application.still_open:
        return Standing.CLOSED
    if application.state is None:
        readable = application.platform == _PUBLISHES_ITS_QUESTIONS
        return Standing.PREPARING if readable else Standing.STUCK
    if application.state == "ready":
        return _standing_of_ready(application.submission)
    return _NOT_READY[application.state]


def waiting_for_the_person(applications: Sequence[WantedApplication]) -> Waiting | None:
    """One thing at a time, in the order of the list."""
    standings = [standing_of(one) for one in applications]
    for standing, (one, many, button) in _WAITING.items():
        if count := standings.count(standing):
            return Waiting(one if count == 1 else f"{count} {many}", button)
    return None


def _standing_of_ready(submission: SubmissionState | None) -> Standing:
    match submission:
        case "approved":
            return Standing.SENDING
        case "stopped":
            return Standing.STOPPED
        case _:
            return Standing.READY
