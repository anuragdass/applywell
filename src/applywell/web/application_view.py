"""What the pages about applications show, in words."""

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final
from urllib.parse import urlencode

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
from applywell.schemas.career import Certification, Education, Job, Language, Link, Skill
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
from applywell.services.application_answers import asks_for_the_resume
from applywell.services.applications import ApplicationView, SettledView
from applywell.services.countries import country_names
from applywell.web.application_form import (
    QuestionField,
    can_be_entered,
    empty_field,
    question_words,
)
from applywell.web.career_page import CHECK_PATH
from applywell.web.hidden_characters import clean_text
from applywell.web.journey import Journey
from applywell.web.setup_steps import RESUME

APPLICATIONS_PATH: Final = "/applications"
_PUBLISHES_ITS_QUESTIONS: Final = "greenhouse"


class Standing(StrEnum):
    NEEDS_YOU = "needs-you"
    PREPARING = "preparing"
    READY = "ready"
    STUCK = "stuck"
    CLOSED = "closed"


@dataclass(frozen=True)
class GroupWords:
    heading: str
    lead: str


GROUPS: Final[Mapping[Standing, GroupWords]] = {
    Standing.NEEDS_YOU: GroupWords(
        "Needs your answers",
        f"{PRODUCT_NAME} asks what your profile does not say, and what only you can decide.",
    ),
    Standing.PREPARING: GroupWords(
        "Being prepared",
        "There is nothing for you to do. You are asked here if something is missing.",
    ),
    Standing.READY: GroupWords(
        "Ready",
        f"Every question has an answer. {PRODUCT_NAME} cannot send applications yet.",
    ),
    Standing.STUCK: GroupWords(
        "You have to apply yourself",
        f"{PRODUCT_NAME} cannot fill in the forms of these jobs. The job's own page has the form.",
    ),
    Standing.CLOSED: GroupWords("No longer open", "These jobs closed before you applied."),
}
_SOURCES: Final[Mapping[AnswerOrigin, str]] = {
    "profile": "From your profile",
    "account": "The email address of your account",
    "resume": "The resume you uploaded",
    "model": "Written by the AI from your profile",
    "person": "Your answer",
    "given_before": "Your answer from an earlier application",
}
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
    facts: tuple[str, ...] = field(repr=False)
    """What the AI rested on, for the person to check."""
    change_path: str | None
    change_words: str = "Change"


@dataclass(frozen=True)
class MissingPart:
    """Something that is added to the profile, not typed into the form."""

    label: str
    words: str
    path: str


@dataclass(frozen=True)
class ApplicationPage:
    title: str
    company: str | None
    places: str
    url: str
    path: str
    standing: Standing
    heading: str
    lead: str
    version: str
    fields: tuple[QuestionField, ...] = field(repr=False)
    missing: tuple[MissingPart, ...]
    settled: tuple[SettledAnswer, ...] = field(repr=False)
    left_empty: tuple[SettledAnswer, ...]


def application_path(application: WantedApplication) -> str:
    return f"{APPLICATIONS_PATH}/{application.posting_id}"


def standing_of(application: WantedApplication) -> Standing:
    if not application.still_open:
        return Standing.CLOSED
    match application.state:
        case "needs_you":
            return Standing.NEEDS_YOU
        case "ready":
            return Standing.READY
        case "cannot_continue":
            return Standing.STUCK
        case "preparing":
            return Standing.PREPARING
        case None:
            readable = application.platform == _PUBLISHES_ITS_QUESTIONS
            return Standing.PREPARING if readable else Standing.STUCK


def grouped(applications: Sequence[WantedApplication]) -> tuple[ApplicationGroup, ...]:
    """What waits for the person comes first. A group with nothing in it is left out."""
    groups = (
        ApplicationGroup(
            standing,
            words,
            tuple(_listed(one) for one in applications if standing_of(one) is standing),
        )
        for standing, words in GROUPS.items()
    )
    return tuple(group for group in groups if group.items)


def application_page(view: ApplicationView, change_path: str) -> ApplicationPage:
    wanted, standing = view.wanted, standing_of(view.wanted)
    open_views = [one for one in view.questions if isinstance(one.outcome, ForThePerson)]
    asks = standing is Standing.NEEDS_YOU
    changes = None if standing in (Standing.STUCK, Standing.CLOSED) else change_path
    return ApplicationPage(
        title=clean_text(wanted.title),
        company=wanted.company and clean_text(wanted.company),
        places=_places(wanted),
        url=wanted.url,
        path=application_path(wanted),
        standing=standing,
        heading=GROUPS[standing].heading,
        lead=_lead(view, standing, len(open_views)),
        version=version_of(view),
        fields=tuple(empty_field(one) for one in open_views if can_be_entered(one.question))
        if asks
        else (),
        missing=tuple(
            _missing(one.question) for one in open_views if not can_be_entered(one.question)
        )
        if asks
        else (),
        settled=tuple(
            _settled(one, changes) for one in view.questions if isinstance(one.outcome, Answered)
        ),
        left_empty=tuple(
            _settled(one, changes)
            for one in view.questions
            if not isinstance(one.outcome, Answered | ForThePerson | ForTheModel)
        ),
    )


def version_of(view: ApplicationView) -> str:
    """Another one as soon as anything on the page is out of date."""
    said = [
        view.wanted.model_dump_json(),
        *(one.outcome.model_dump_json() for one in view.questions),
    ]
    return hashlib.sha256("\n".join(said).encode()).hexdigest()[:32]


def waiting_sentence(applications: Sequence[WantedApplication]) -> str | None:
    waiting = sum(standing_of(one) is Standing.NEEDS_YOU for one in applications)
    if not waiting:
        return None
    return (
        "1 application needs your answers."
        if waiting == 1
        else f"{waiting} applications need your answers."
    )


def fact_words(value: FactValue) -> str:
    match value:
        case Job() | Education() | Skill() | Certification() | Language():
            return _career_words(value)
        case FullName(name=name):
            return name
        case Link(url=url):
            return url
        case Phone(number=number):
            return number
        case Residence(city=city, country=country):
            return f"{city}, {country_names()[country]}"
        case WorkEligibility() | JobPreferences() | Markets():
            return _WHOLE_PARTS[type(value)]


def _career_words(value: Job | Education | Skill | Certification | Language) -> str:
    match value:
        case Job(title=title, employer=employer):
            return " at ".join(filter(None, (title, employer)))
        case Education(degree=degree, field=subject, institution=school):
            return ", ".join(filter(None, (degree, subject, school)))
        case Skill(name=name) | Certification(name=name) | Language(name=name):
            return name


def _lead(view: ApplicationView, standing: Standing, open_questions: int) -> str:
    if standing is Standing.STUCK and view.wanted.state is None:
        return (
            f"{PRODUCT_NAME} cannot read the forms of this site yet. "
            "You can apply on the job's own page."
        )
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


def _listed(application: WantedApplication) -> ListedApplication:
    waiting = application.open_questions
    asks = standing_of(application) is Standing.NEEDS_YOU
    return ListedApplication(
        title=clean_text(application.title),
        company=application.company and clean_text(application.company),
        places=_places(application),
        path=application_path(application),
        note=(f"{waiting} question{'' if waiting == 1 else 's'}" if asks else None),
    )


def _places(application: WantedApplication) -> str:
    return ", ".join(filter(None, map(clean_text, application.places)))


def _missing(question: Question) -> MissingPart:
    label = question_words(question)
    if asks_for_the_resume(question):
        return MissingPart(label, "Add your resume", Journey.PROFILE.path_of(RESUME))
    return MissingPart(label, "Add it to your profile", CHECK_PATH)


def _settled(view: SettledView, change_path: str | None) -> SettledAnswer:
    question, outcome = view.question, view.outcome
    answered = outcome if isinstance(outcome, Answered) else None
    by_the_model = answered is not None and answered.origin == "model"
    return SettledAnswer(
        label=question_words(question),
        lines=_answer_lines(view, answered) if answered else (),
        source=_SOURCES[answered.origin] if answered else None,
        facts=tuple(clean_text(fact_words(fact.value)) for fact in view.facts)
        if by_the_model
        else (),
        change_path=change_path and _place_to_change(question, change_path),
        change_words="Change" if answered else "Fill in",
    )


def _place_to_change(question: Question, change_path: str) -> str:
    if can_be_entered(question):
        return f"{change_path}?{urlencode({'question': question.id})}"
    return _missing(question).path


def _answer_lines(view: SettledView, answered: Answered) -> tuple[str, ...]:
    match answered.value:
        case TextAnswer(text=text):
            return tuple(filter(None, map(clean_text, text.splitlines())))
        case ChoiceAnswer(choice_ids=chosen, free_text=beside):
            labels = {one.id: clean_text(one.label) for one in view.question.choices}
            return (*(labels[one] for one in chosen), *((beside,) if beside else ()))
        case AgreedAnswer():
            return ("Agreed",)
        case ResumeAnswer():
            return ("Your resume",)
        case HistoryAnswer():
            return _history_lines(view.facts)


def _history_lines(facts: Sequence[ConfirmedFact]) -> tuple[str, ...]:
    return tuple(clean_text(fact_words(fact.value)) for fact in facts)
