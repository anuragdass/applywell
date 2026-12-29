"""How the standings of applications are called."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from applywell import PRODUCT_NAME
from applywell.services.application_standing import Standing


@dataclass(frozen=True)
class GroupWords:
    heading: str
    lead: str


@dataclass(frozen=True)
class Surroundings:
    """What the words about an application depend on besides the application."""

    now: datetime
    per_day: int


BY_HAND_ONLY: Final = (
    "This employer wants you to have an account with it before it shows the form, so only you can "
    "apply. Open the job, apply there, and come back to say so."
)
HELD_BACK: Final = (
    "There is nothing for you to do now, unless you have paused the agent. You are asked if "
    "something is missing, and it is not sent before you approve it."
)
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
    Standing.STUCK: GroupWords(
        "You have to apply yourself",
        f"{PRODUCT_NAME} cannot fill in the forms of these jobs. The job's own page has the form.",
    ),
    Standing.PREPARING: GroupWords(
        "Being prepared",
        "There is nothing for you to do now, unless you have paused the agent. You are asked if "
        "something is missing, and before anything is sent, unless autopilot is on.",
    ),
    Standing.SENDING: GroupWords(
        "Being sent",
        "They are sent one after another, and none while the agent is paused.",
    ),
    Standing.SENT: GroupWords("Sent", "The jobs you have applied for."),
    Standing.CLOSED: GroupWords("No longer open", "These jobs closed before you applied."),
}
