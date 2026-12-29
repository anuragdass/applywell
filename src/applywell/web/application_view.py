"""What the pages about applications show, in words."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Final
from urllib.parse import urlencode
from uuid import UUID

from applywell import PRODUCT_NAME
from applywell.schemas.application_answers import (
    AgreedAnswer,
    Answered,
    AnswerOrigin,
    ChoiceAnswer,
    ForTheModel,
    ForThePerson,
    HistoryAnswer,
    ResumeAnswer,
    TextAnswer,
)
from applywell.schemas.application_forms import Question
from applywell.schemas.applications import WantedApplication
from applywell.schemas.career import (
    Achievement,
    Certification,
    Education,
    Job,
    Language,
    Link,
    Skill,
)
from applywell.schemas.profile import (
    ConfirmedFact,
    FactValue,
    FullName,
    JobPreferences,
    Markets,
    Phone,
    Residence,
    WorkEligibility,
)
from applywell.schemas.submission_states import BEGUN_STATES, SENT_OUT_STATES
from applywell.services.application_answers import asks_for_the_resume
from applywell.services.application_standing import Standing, standing_of
from applywell.services.applications import ApplicationView, SettledView
from applywell.services.interviews import can_prepare_for_interview
from applywell.services.places import place_words
from applywell.services.recruiter_emails import may_write_about
from applywell.services.waiting_alerts import email_path
from applywell.web.application_form import (
    QuestionField,
    can_be_entered,
    filled_field,
    question_words,
    suggestion_of,
)
from applywell.web.application_paths import application_path, interview_path
from applywell.web.application_standing import (
    BY_HAND_ONLY,
    GROUPS,
    GroupWords,
    Surroundings,
)
from applywell.web.career_page import CHECK_PATH
from applywell.web.days import date_in_words
from applywell.web.hidden_characters import clean_text
from applywell.web.job_paths import decision_path
from applywell.web.journey import Journey
from applywell.web.resume_choice_view import (
    UPLOADED_RESUME,
    GoingResume,
    ResumePart,
    resume_part,
    resume_that_goes,
)
from applywell.web.sending_view import (
    BY_HAND,
    SendingChoice,
    SendingPart,
    day_of,
    sending_part,
)
from applywell.web.setup_steps import RESUME

_SOURCES: Final[Mapping[AnswerOrigin, str]] = {
    "profile": "From your profile",
    "account": "The email address of your account",
    "resume": UPLOADED_RESUME.source,
    "model": "Written by the AI from your profile",
    "person": "Your answer",
    "given_before": "Your answer from an earlier application",
}
_BY_AUTOPILOT: Final = "By autopilot"
_TO_APPROVE_AGAIN: Final = "To approve again"
_WHOLE_PARTS: Final[Mapping[type[WorkEligibility | JobPreferences | Markets], str]] = {
    WorkEligibility: "Your work permission",
    JobPreferences: "The jobs you want",
    Markets: "The countries you look for jobs in",
}


@dataclass(frozen=True)
class ListedApplication:
    title: str
    company: str | None
    places: str
    path: str
    note: str | None
    tone: str


@dataclass(frozen=True)
class ApplicationGroup:
    standing: Standing
    words: GroupWords
    items: tuple[ListedApplication, ...]


@dataclass(frozen=True)
class SettledAnswer:
    label: str
    lines: tuple[str, ...] = field(repr=False)
    source: str | None
    is_suggested: bool
    """Whether there is an answer that the person has not taken yet."""
    change_path: str | None
    change_words: str = "Change"


@dataclass(frozen=True)
class MissingPart:
    """Something that is added to the profile, not typed into the form."""

    title: str
    words: str
    path: str


@dataclass(frozen=True)
class ApplicationPage:
    job_id: UUID
    title: str
    company: str | None
    places: str
    url: str
    path: str
    standing: Standing
    heading: str
    lead: str
    version: str
    profile_version: str
    chosen_by_agent: bool
    skip_path: str | None
    """Where the person says that they do not want the job after all."""
    sending: SendingPart | None = field(repr=False)
    choices: tuple[SendingChoice, ...]
    is_for_the_person: bool
    can_change: bool
    resume: ResumePart | None
    interview_path: str | None
    email_path: str | None
    settled_heading: str
    fields: tuple[QuestionField, ...] = field(repr=False)
    missing: tuple[MissingPart, ...]
    settled: tuple[SettledAnswer, ...] = field(repr=False)
    left_empty: tuple[SettledAnswer, ...]


def grouped(
    applications: Sequence[WantedApplication], surroundings: Surroundings
) -> tuple[ApplicationGroup, ...]:
    """What waits for the person comes first. A group with nothing in it is left out."""
    groups = (
        ApplicationGroup(
            standing,
            words,
            tuple(
                _listed(one, surroundings) for one in applications if standing_of(one) is standing
            ),
        )
        for standing, words in GROUPS.items()
    )
    return tuple(group for group in groups if group.items)


def application_page(
    view: ApplicationView, change_path: str, surroundings: Surroundings
) -> ApplicationPage:
    wanted, standing = view.wanted, standing_of(view.wanted)
    sending = sending_part(view, standing, surroundings)
    changes = change_path if _can_change(wanted, standing) else None
    open_views = [one for one in view.questions if isinstance(one.outcome, ForThePerson)]
    asked = open_views if standing is Standing.NEEDS_YOU else []
    # What stands in the profile was not sent, when the person applied without it.
    shown = () if wanted.submission == "by_hand" else view.questions
    resume = resume_that_goes(view)
    return ApplicationPage(
        job_id=wanted.posting_id,
        title=clean_text(wanted.title),
        company=wanted.company and clean_text(wanted.company),
        places=_places(wanted),
        url=wanted.url,
        path=application_path(wanted),
        standing=standing,
        heading=GROUPS[standing].heading,
        lead=sending.lead if sending else _lead(view, standing, len(open_views)),
        version=view.version,
        profile_version=view.profile_version,
        chosen_by_agent=wanted.chosen_by_agent,
        skip_path=None if _is_settled(wanted, standing) else decision_path(wanted.posting_id),
        sending=sending,
        choices=_choices(sending, standing),
        is_for_the_person=standing is Standing.STUCK
        or (sending is not None and sending.is_for_the_person),
        can_change=changes is not None,
        resume=resume_part(view, can_change=changes is not None),
        interview_path=interview_path(wanted) if can_prepare_for_interview(view) else None,
        email_path=email_path(wanted.posting_id) if may_write_about(view) else None,
        settled_heading=_settled_heading(view),
        fields=tuple(filled_field(one) for one in asked if can_be_entered(one.question)),
        missing=tuple(_missing(one.question) for one in asked if not can_be_entered(one.question)),
        settled=tuple(
            _settled(one, changes, resume) for one in shown if isinstance(one.outcome, Answered)
        ),
        left_empty=tuple(
            _settled(one, changes)
            for one in shown
            if not isinstance(one.outcome, Answered | ForThePerson | ForTheModel)
        ),
    )


def _settled_heading(view: ApplicationView) -> str:
    if view.wanted.submission not in SENT_OUT_STATES:
        return "Answers for this application"
    return "What was filled in for you" if view.finished_by_hand else "What was sent"


def _can_change(wanted: WantedApplication, standing: Standing) -> bool:
    return wanted.submission not in BEGUN_STATES and standing not in (
        Standing.STUCK,
        Standing.CLOSED,
    )


def _is_settled(wanted: WantedApplication, standing: Standing) -> bool:
    return wanted.submission in BEGUN_STATES or standing is Standing.CLOSED


def _choices(sending: SendingPart | None, standing: Standing) -> tuple[SendingChoice, ...]:
    if standing is Standing.STUCK:
        return (BY_HAND,)
    return sending.choices if sending else ()


def fact_words(value: FactValue) -> str:
    match value:
        case Job() | Education() | Skill() | Certification() | Language() | Achievement():
            return _career_words(value)
        case FullName(name=name):
            return name
        case Link(url=url):
            return url
        case Phone(number=number):
            return number
        case Residence():
            return place_words(value)
        case WorkEligibility() | JobPreferences() | Markets():
            return _WHOLE_PARTS[type(value)]


def _career_words(value: Job | Education | Skill | Certification | Language | Achievement) -> str:
    match value:
        case Job(title=title, employer=employer):
            return " at ".join(filter(None, (title, employer)))
        case Education(degree=degree, field=subject, institution=school):
            return ", ".join(filter(None, (degree, subject, school)))
        case (
            Skill(name=name)
            | Certification(name=name)
            | Language(name=name)
            | Achievement(name=name)
        ):
            return name


def _lead(view: ApplicationView, standing: Standing, open_questions: int) -> str:
    if standing is Standing.STUCK and view.wanted.by_hand_only:
        return BY_HAND_ONLY
    if standing is Standing.STUCK:
        named = [clean_text(label) for label in (*view.unreadable, *_impossible(view)) if label]
        which = f"the question “{named[0]}”" if named else "one of its questions"
        return (
            f"{PRODUCT_NAME} cannot fill in {which}, and the form needs it. "
            "You can apply on the job's own page."
        )
    if standing is Standing.CLOSED:
        return "This job closed before you applied."
    if standing is Standing.NEEDS_YOU:
        count = "1 question is" if open_questions == 1 else f"{open_questions} questions are"
        return f"{count} open. {GROUPS[standing].lead}"
    return GROUPS[standing].lead


def _impossible(view: ApplicationView) -> list[str]:
    return [
        one.question.label
        for one in view.questions
        if isinstance(one.outcome, ForThePerson)
        and one.question.kind in ("file", "unsupported")
        and not (can_be_entered(one.question) or asks_for_the_resume(one.question))
    ]


def _listed(application: WantedApplication, surroundings: Surroundings) -> ListedApplication:
    return ListedApplication(
        title=clean_text(application.title),
        company=application.company and clean_text(application.company),
        places=_places(application),
        path=application_path(application),
        note=_note(application, surroundings),
        tone="warning" if standing_of(application) is Standing.NEEDS_YOU else "neutral",
    )


def _note(application: WantedApplication, surroundings: Surroundings) -> str | None:
    match standing_of(application):
        case Standing.NEEDS_YOU:
            waiting = application.open_questions
            return f"{waiting} question{'' if waiting == 1 else 's'}"
        case Standing.SENT:
            day = day_of(application.ended_at, surroundings)
            return ", ".join(filter(None, (_sender(application), day))) or None
        case Standing.SENDING if application.approved_by_agent:
            return _BY_AUTOPILOT
        case Standing.READY if application.approval_ended:
            return _TO_APPROVE_AGAIN
        case Standing.PREPARING if _loses_its_approval(application):
            return _TO_APPROVE_AGAIN
        case _:
            return None


def _loses_its_approval(application: WantedApplication) -> bool:
    return application.approval_ended or (
        application.submission == "approved" and not application.approved_by_agent
    )


def _sender(application: WantedApplication) -> str | None:
    if application.submission == "by_hand":
        return "By you"
    return _BY_AUTOPILOT if application.approved_by_agent else None


def _places(application: WantedApplication) -> str:
    return ", ".join(filter(None, map(clean_text, application.places)))


def _missing(question: Question) -> MissingPart:
    if asks_for_the_resume(question):
        path = Journey.PROFILE.path_of(RESUME)
        return MissingPart("This application needs your resume", "Add your resume", path)
    if question.kind == "education_history":
        title = "This application asks for your studies and the level of each degree"
        return MissingPart(title, "Complete them in your profile", CHECK_PATH)
    title = f"This application needs: {question_words(question)}"
    return MissingPart(title, "Add it to your profile", CHECK_PATH)


def _settled(
    view: SettledView, change_path: str | None, resume: GoingResume = UPLOADED_RESUME
) -> SettledAnswer:
    question, outcome = view.question, view.outcome
    answered = outcome if isinstance(outcome, Answered) else None
    is_suggested = suggestion_of(view) is not None
    return SettledAnswer(
        label=question_words(question),
        lines=_answer_lines(view, answered, resume) if answered else (),
        source=_source(answered, resume) if answered else None,
        is_suggested=is_suggested,
        change_path=change_path and _place_to_change(question, change_path),
        change_words="Change" if answered else "See the suggestion" if is_suggested else "Fill in",
    )


def _source(answered: Answered, resume: GoingResume) -> str:
    return resume.source if answered.origin == "resume" else _SOURCES[answered.origin]


def _place_to_change(question: Question, change_path: str) -> str:
    if can_be_entered(question):
        return f"{change_path}?{urlencode({'question': question.id})}"
    return _missing(question).path


def _answer_lines(view: SettledView, answered: Answered, resume: GoingResume) -> tuple[str, ...]:
    match answered.value:
        case TextAnswer(text=text) if view.question.kind == "date":
            return (date_in_words(date.fromisoformat(text)),)
        case TextAnswer(text=text):
            return tuple(filter(None, map(clean_text, text.splitlines())))
        case ChoiceAnswer(choice_ids=chosen, free_text=beside):
            labels = {one.id: clean_text(one.label) for one in view.question.choices}
            return (*(labels[one] for one in chosen), *((beside,) if beside else ()))
        case AgreedAnswer():
            return ("Agreed",)
        case ResumeAnswer():
            return (resume.name,)
        case HistoryAnswer():
            return _history_lines(view.facts)


def _history_lines(facts: Sequence[ConfirmedFact]) -> tuple[str, ...]:
    return tuple(clean_text(fact_words(fact.value)) for fact in facts)
