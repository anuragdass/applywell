"""What the page about an interview shows, in words."""

from dataclasses import dataclass, field

from applywell.schemas.interviews import InterviewQuestion, InterviewState
from applywell.services.interviews import InterviewView
from applywell.web.application_paths import application_path
from applywell.web.hidden_characters import clean_text


@dataclass(frozen=True)
class ShownQuestion:
    text: str
    asked_for: str
    from_the_profile: tuple[str, ...] = field(repr=False)


@dataclass(frozen=True)
class InterviewPage:
    title: str
    company: str | None
    application_path: str
    state: InterviewState | None
    """None before the person has asked."""
    can_ask: bool
    questions: tuple[ShownQuestion, ...] = field(repr=False)


def interview_page(view: InterviewView) -> InterviewPage | None:
    """None when there is nothing to show and nothing to ask for."""
    if view.interview is None and not view.can_ask:
        return None
    wanted = view.application.wanted
    return InterviewPage(
        title=clean_text(wanted.title),
        company=wanted.company and clean_text(wanted.company),
        application_path=application_path(wanted),
        state=view.interview.state if view.interview else None,
        can_ask=view.can_ask,
        questions=tuple(map(_shown, view.interview.questions)) if view.interview else (),
    )


def _shown(question: InterviewQuestion) -> ShownQuestion:
    return ShownQuestion(
        text=clean_text(question.text),
        asked_for=clean_text(question.asked_for),
        from_the_profile=tuple(map(clean_text, question.from_the_profile)),
    )
