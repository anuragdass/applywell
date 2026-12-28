"""How the standings of applications are called, and what they ask of the person."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from applywell import PRODUCT_NAME
from applywell.schemas.applications import WantedApplication
from applywell.services.application_standing import Standing, standing_of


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


def waiting_for_the_person(applications: Sequence[WantedApplication]) -> Waiting | None:
    """One thing at a time, in the order of the list."""
    standings = [standing_of(one) for one in applications]
    for standing, (one, many, button) in _WAITING.items():
        if count := standings.count(standing):
            return Waiting(one if count == 1 else f"{count} {many}", button)
    return None
