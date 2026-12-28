"""What the page of an application says about its sending, and what the person can do."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final, Literal

from pydantic import AwareDatetime, BaseModel

from applywell import PRODUCT_NAME
from applywell.schemas.applications import WantedApplication
from applywell.schemas.form_entries import EntryObstacle, EntryProblem
from applywell.schemas.submission_states import Stop, StopReason
from applywell.services.application_standing import Standing
from applywell.services.applications import ApplicationView, SettledView
from applywell.web.application_form import can_be_entered, question_words
from applywell.web.application_standing import Surroundings
from applywell.web.days import ShownDay
from applywell.web.hidden_characters import clean_text
from applywell.web.journey import Journey
from applywell.web.reason import ReasonLink
from applywell.web.setup_steps import RESUME

type SendingAction = Literal[
    "approve", "withdraw", "arrived", "not_arrived", "by_hand", "not_by_hand"
]


class SendingForm(BaseModel):
    action: SendingAction
    seen: str


@dataclass(frozen=True)
class SendingChoice:
    action: SendingAction
    label: str
    main: bool = False


@dataclass(frozen=True)
class ShownProblem:
    label: str
    words: str
    offered: tuple[str, ...]
    question_id: str | None
    """None when there is no answer that the person could change."""


@dataclass(frozen=True)
class SendingPart:
    lead: str
    problems: tuple[ShownProblem, ...] = field(default=(), repr=False)
    link: ReasonLink | None = None
    choices: tuple[SendingChoice, ...] = ()


_OPEN_YOURSELF: Final = "You can apply on the job's own page."
_STOPS: Final[Mapping[StopReason, str]] = {
    "page_differs": "The form on the employer's page could not be filled in completely.",
    "form_gone": f"The employer's page no longer has a form that {PRODUCT_NAME} can fill in.",
    "page_failed": "The employer's page did not work.",
    "security_code": (
        "The employer's page sent a code to your email address and asks for it. "
        f"{PRODUCT_NAME} cannot enter it yet."
    ),
    "captcha": "The employer's page asks for a check that only a person can do.",
    "answers_refused": "The employer's page did not accept every answer.",
    "file_refused": "The employer's page did not accept the file of your resume.",
    "refused": "The employer's page did not accept the application, and did not say why.",
    "not_arrived": "You said that this application has not arrived.",
}
_WORTH_ANOTHER_TRY: Final[tuple[StopReason, ...]] = ("page_failed", "not_arrived")
_OBSTACLES: Final[Mapping[EntryObstacle, str]] = {
    "not_on_page": "The page does not have this question.",
    "not_offered": "The page does not offer your answer.",
    "too_long": "Your answer is too long for the page.",
    "not_taken": "The page did not accept your answer.",
    "unanswered": "The page needs an answer to this.",
}
_APPROVE: Final = SendingChoice("approve", "Send this application", main=True)
_SEND_AGAIN: Final = SendingChoice("approve", "Send it again", main=True)
_TRY_AGAIN: Final = SendingChoice("approve", "Try again")
_WITHDRAW: Final = SendingChoice("withdraw", "Do not send it yet")
_ARRIVED: Final = SendingChoice("arrived", "It has arrived")
_NOT_ARRIVED: Final = SendingChoice("not_arrived", "It has not arrived")
_BY_HAND: Final = SendingChoice("by_hand", "I have applied myself")
BY_HAND_FIRST: Final = SendingChoice("by_hand", "I have applied myself", main=True)
_NOT_BY_HAND: Final = SendingChoice("not_by_hand", "I have not applied")


def sending_part(
    view: ApplicationView, standing: Standing, surroundings: Surroundings
) -> SendingPart | None:
    """None while nothing about the application is ready to be sent."""
    wanted = view.wanted
    match standing:
        case Standing.READY:
            lead = (
                "Every question has an answer. Check them below. Nothing is sent before you say so."
            )
            return SendingPart(lead, choices=(_APPROVE, _BY_HAND))
        case Standing.STOPPED if wanted.stop:
            return _stopped(wanted.stop, view.questions)
        case Standing.SENDING:
            return _sending(wanted, surroundings.per_day)
        case Standing.UNCONFIRMED:
            return SendingPart(
                f"This application was sent{_on(wanted.ended_at, surroundings)}, but the page of "
                "the employer did not say whether it arrived. Look for an email from them, also "
                "among your spam. It is not sent again unless you say that it has not arrived.",
                choices=(_ARRIVED, _NOT_ARRIVED),
            )
        case Standing.SENT:
            return _sent(wanted, surroundings)
        case _:
            return None


def day_of(moment: AwareDatetime | None, surroundings: Surroundings) -> str | None:
    return ShownDay.seen_from(surroundings.now, moment).date_words if moment else None


def _stopped(stop: Stop, questions: Sequence[SettledView]) -> SendingPart:
    again = stop.reason in _WORTH_ANOTHER_TRY
    lead = f"{_STOPS[stop.reason]} The employer has not received your application."
    return SendingPart(
        lead if again else f"{lead} {_OPEN_YOURSELF}",
        problems=tuple(_shown(one, questions) for one in stop.problems),
        link=ReasonLink(words="Change your resume", path=Journey.PROFILE.path_of(RESUME))
        if stop.reason == "file_refused"
        else None,
        choices=(_SEND_AGAIN, _BY_HAND) if again else (BY_HAND_FIRST, _TRY_AGAIN),
    )


def _shown(problem: EntryProblem, questions: Sequence[SettledView]) -> ShownProblem:
    asked = next(
        (one.question for one in questions if one.question.id == problem.question_id), None
    )
    label = question_words(asked) if asked else clean_text(problem.asked)
    return ShownProblem(
        label=label or "A question without words",
        words=_OBSTACLES[problem.obstacle],
        offered=tuple(filter(None, map(clean_text, problem.offered))),
        question_id=asked.id if asked and can_be_entered(asked) else None,
    )


def _sending(wanted: WantedApplication, per_day: int) -> SendingPart:
    if wanted.submission == "sending":
        return SendingPart("It is being sent right now.")
    most = "one application is" if per_day == 1 else f"{per_day} applications are"
    return SendingPart(
        f"You have approved this application, and it is sent when its turn comes. At most {most} "
        "sent in 24 hours, and none while the agent is paused.",
        choices=(_WITHDRAW,),
    )


def _sent(wanted: WantedApplication, surroundings: Surroundings) -> SendingPart:
    day = _on(wanted.ended_at, surroundings)
    if wanted.submission == "by_hand":
        return SendingPart(
            f"You said{day} that you have applied yourself.", choices=(_NOT_BY_HAND,)
        )
    return SendingPart(f"This application was sent{day}. Below is what the employer received.")


def _on(moment: AwareDatetime | None, surroundings: Surroundings) -> str:
    day = day_of(moment, surroundings)
    return f" on {day}" if day else ""
