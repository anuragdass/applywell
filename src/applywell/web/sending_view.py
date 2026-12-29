"""What the page of an application says about its sending, and what the person can do."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final, Literal

from pydantic import AwareDatetime, BaseModel

from applywell import PRODUCT_NAME
from applywell.schemas.application_forms import Question
from applywell.schemas.applications import WantedApplication
from applywell.schemas.form_entries import EntryObstacle, EntryProblem
from applywell.schemas.submission_states import Stop, StopReason
from applywell.services.application_standing import Standing
from applywell.services.applications import ApplicationView, SettledView
from applywell.web.application_form import WITHOUT_WORDS, can_be_entered, question_words
from applywell.web.application_paths import live_path
from applywell.web.application_standing import Surroundings
from applywell.web.days import ShownDay
from applywell.web.hidden_characters import clean_text
from applywell.web.journey import Journey
from applywell.web.reason import ReasonLink
from applywell.web.setup_steps import RESUME

type SendingAction = Literal[
    "approve", "finish", "withdraw", "arrived", "not_arrived", "by_hand", "not_by_hand"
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
    is_for_the_person: bool = False
    """Whether only the person can apply, on the page of the job."""


_OPEN_YOURSELF: Final = "You can apply on the job's own page."
_FINISH_HERE: Final = (
    "You can finish it here: the page opens with your answers filled in, and you do the rest."
)
STOPS: Final[Mapping[StopReason, str]] = {
    "page_differs": "The form on the employer's page could not be filled in completely.",
    "form_gone": f"The employer's page no longer has a form that {PRODUCT_NAME} can fill in.",
    "page_failed": "The employer's page did not work.",
    "no_reaction": "The employer's page did nothing when its button to send was pressed.",
    "security_code": "The employer's page asks for a code that it sends to your email address.",
    "captcha": "The employer's page asks for a check that only a person can do.",
    "answers_refused": "The employer's page did not accept every answer.",
    "file_refused": "The employer's page did not accept the file of your resume.",
    "refused": "The employer's page did not accept the application, and did not say why.",
    "not_arrived": "You said that this application has not arrived.",
    "not_finished": "The employer's page was closed before the application was sent.",
}
_FOR_THE_PERSON: Final[tuple[StopReason, ...]] = (
    "page_differs",
    "no_reaction",
    "security_code",
    "captcha",
    "answers_refused",
    "refused",
    "not_finished",
)
_WORTH_ANOTHER_TRY: Final[tuple[StopReason, ...]] = ("page_failed", "not_arrived")
_OBSTACLES: Final[Mapping[EntryObstacle, str]] = {
    "not_on_page": "The page does not have this question.",
    "not_offered": "The page does not offer your answer.",
    "too_long": "Your answer is too long for the page.",
    "not_taken": "The page did not accept your answer.",
    "unanswered": "The page needs an answer to this.",
}
_UNCERTAIN_PLACE: Final = (
    "The page does not show for certain which place is yours. It helps to add your state or region "
    "to your profile."
)
_APPROVE: Final = SendingChoice("approve", "Send this application", main=True)
_SEND_AGAIN: Final = SendingChoice("approve", "Send it again", main=True)
_TRY_AGAIN: Final = SendingChoice("approve", "Try again")
_FINISH: Final = SendingChoice("finish", "Finish it yourself", main=True)
_WITHDRAW: Final = SendingChoice("withdraw", "Do not send it yet")
_ARRIVED: Final = SendingChoice("arrived", "It has arrived")
_NOT_ARRIVED: Final = SendingChoice("not_arrived", "It has not arrived")
BY_HAND: Final = SendingChoice("by_hand", "I have applied myself")
_NOT_BY_HAND: Final = SendingChoice("not_by_hand", "I have not applied")


_TO_APPROVE: Final = (
    "Every question has an answer. Read them, then send. Nothing is sent before you say so."
)
_TO_APPROVE_AGAIN: Final = (
    "You approved this before, but it has not been sent, because its answers were changed or "
    "looked at again since. Read it once more, then send."
)
_LOOKED_AT_AGAIN: Final = (
    "Something that its answers rest on has changed, such as your profile or the employer's form, "
    f"so {PRODUCT_NAME} looks at them again. Nothing is sent before that is done, and it waits "
    "while the agent is paused."
)


def sending_part(
    view: ApplicationView, standing: Standing, surroundings: Surroundings
) -> SendingPart | None:
    """None while nothing about the application is ready to be sent."""
    wanted = view.wanted
    match standing:
        case Standing.READY:
            lead = _TO_APPROVE_AGAIN if wanted.approval_ended else _TO_APPROVE
            return SendingPart(lead, choices=(_APPROVE, BY_HAND))
        case Standing.PREPARING if (
            wanted.is_outdated or wanted.approval_ended or wanted.submission == "approved"
        ):
            return _outdated(wanted)
        case Standing.STOPPED if wanted.stop:
            return _stopped(wanted.stop, view.questions)
        case Standing.SENDING:
            return _sending(wanted, surroundings.per_day)
        case Standing.SENT | Standing.UNCONFIRMED:
            return _sent(view, surroundings)
        case _:
            return None


def day_of(moment: AwareDatetime | None, surroundings: Surroundings) -> str | None:
    return ShownDay.seen_from(surroundings.now, moment).date_words if moment else None


def loses_its_approval(wanted: WantedApplication) -> bool:
    return wanted.approval_ended or (
        wanted.submission == "approved" and not wanted.approved_by_agent
    )


def _outdated(wanted: WantedApplication) -> SendingPart:
    then = ""
    if loses_its_approval(wanted):
        then = " Your approval was for the answers as they were, so you are asked for it again."
    elif wanted.held_back:
        then = " It is then not sent before you approve it."
    elif wanted.approved_by_agent:
        then = " Autopilot then decides again whether it is sent."
    is_approved = wanted.submission == "approved"
    return SendingPart(
        f"{_LOOKED_AT_AGAIN}{then}", choices=(_WITHDRAW if is_approved else BY_HAND,)
    )


def _stopped(stop: Stop, questions: Sequence[SettledView]) -> SendingPart:
    advice, choices = _ways_on(stop.reason)
    lead = f"{STOPS[stop.reason]} The employer has not received your application."
    return SendingPart(
        f"{lead} {advice}" if advice else lead,
        problems=tuple(_shown(one, questions) for one in stop.problems),
        link=ReasonLink(words="Change your resume", path=Journey.PROFILE.path_of(RESUME))
        if stop.reason == "file_refused"
        else None,
        choices=choices,
        is_for_the_person=advice == _OPEN_YOURSELF,
    )


def _ways_on(reason: StopReason) -> tuple[str | None, tuple[SendingChoice, ...]]:
    if reason in _WORTH_ANOTHER_TRY:
        return None, (_SEND_AGAIN, BY_HAND)
    if reason in _FOR_THE_PERSON:
        return _FINISH_HERE, (_FINISH, _TRY_AGAIN, BY_HAND)
    return _OPEN_YOURSELF, (BY_HAND, _TRY_AGAIN)


def _shown(problem: EntryProblem, questions: Sequence[SettledView]) -> ShownProblem:
    asked = next(
        (one.question for one in questions if one.question.id == problem.question_id), None
    )
    label = question_words(asked) if asked else clean_text(problem.asked)
    return ShownProblem(
        label=label or WITHOUT_WORDS,
        words=_UNCERTAIN_PLACE
        if _is_uncertain_place(problem, asked)
        else _OBSTACLES[problem.obstacle],
        offered=tuple(filter(None, map(clean_text, problem.offered))),
        question_id=asked.id if asked and can_be_entered(asked) else None,
    )


def _is_uncertain_place(problem: EntryProblem, asked: Question | None) -> bool:
    return (
        asked is not None
        and asked.kind == "location"
        and problem.obstacle == "not_offered"
        and bool(problem.offered)
    )


def _sending(wanted: WantedApplication, per_day: int) -> SendingPart:
    if wanted.submission == "sending":
        return SendingPart("It is being sent right now.")
    if wanted.attended:
        return SendingPart(
            "You are finishing this application yourself, on the employer's page.",
            link=ReasonLink(words="Go to the page", path=live_path(wanted)),
            choices=(_WITHDRAW,),
        )
    if wanted.approved_by_agent:
        return SendingPart(
            "Autopilot has approved this application, and it is sent when its turn comes. No more "
            "are sent in a day than you allow in Settings, and none while the agent is paused.",
            choices=(_WITHDRAW,),
        )
    most = "one application is" if per_day == 1 else f"{per_day} applications are"
    return SendingPart(
        f"You have approved this application, and it is sent when its turn comes. At most {most} "
        "sent in 24 hours, and none while the agent is paused.",
        choices=(_WITHDRAW,),
    )


def _sent(view: ApplicationView, surroundings: Surroundings) -> SendingPart:
    wanted = view.wanted
    day = _on(wanted.ended_at, surroundings)
    if wanted.submission == "unconfirmed":
        return SendingPart(
            f"This application was sent{day}, but the page of the employer did not say whether it "
            "arrived. Look for an email from them, also among your spam. It is not sent again "
            "unless you say that it has not arrived.",
            choices=(_ARRIVED, _NOT_ARRIVED),
        )
    if wanted.submission == "by_hand":
        return SendingPart(
            f"You said{day} that you have applied yourself.", choices=(_NOT_BY_HAND,)
        )
    if view.finished_by_hand:
        return SendingPart(
            f"You finished this application on the employer's page, and it was sent{day}. "
            "What you changed there is not shown below."
        )
    if wanted.approved_by_agent:
        return SendingPart(
            f"Autopilot sent this application{day}. Below is what the employer received."
        )
    return SendingPart(f"This application was sent{day}. Below is what the employer received.")


def _on(moment: AwareDatetime | None, surroundings: Surroundings) -> str:
    day = day_of(moment, surroundings)
    return f" on {day}" if day else ""
