"""What the profile page shows: every answer given at setup, and what is still missing."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

import phonenumbers

from applywell import PRODUCT_NAME
from applywell.schemas.career import CareerKind
from applywell.schemas.career_facts import CareerCounts
from applywell.schemas.profile import (
    ConfirmedFact,
    FullName,
    JobPreferences,
    Phone,
    Residence,
    WorkEligibilityQuestions,
)
from applywell.schemas.stored_resumes import ResumeSummary
from applywell.services.applications import AnswerForAllJobs
from applywell.services.places import place_words
from applywell.services.profile import chosen_markets, saved_job_preferences
from applywell.web.basics_form import MARKET_NAMES
from applywell.web.check_wording import ADD_YOUR_FACTS, CHECK_WHAT_WAS_READ, waiting_sentence
from applywell.web.job_preferences_form import LEVEL_NAMES, WORKPLACE_NAMES
from applywell.web.journey import Journey
from applywell.web.resume_wording import state_sentence
from applywell.web.setup_steps import (
    BASICS,
    JOB_PREFERENCES,
    RESUME,
    WORK_ELIGIBILITY,
    SetupStep,
)

GIVEN_PATH: Final = "/profile/answers"
NOT_GIVEN = "Not given yet"
NOT_ANSWERED = "Not answered yet"
CHOOSE_COUNTRIES_FIRST = "Choose the countries to look for jobs in first, under “About you”."
_COUNTED: Final[Mapping[CareerKind, tuple[str, str]]] = {
    "job": ("job", "jobs"),
    "education": ("place of study", "places of study"),
    "skill": ("skill", "skills"),
    "certification": ("certificate", "certificates"),
    "language": ("language", "languages"),
    "achievement": ("award", "awards"),
    "link": ("link", "links"),
}


@dataclass(frozen=True)
class Answer:
    label: str
    values: tuple[str, ...] = field(repr=False)
    missing: bool = False


@dataclass(frozen=True)
class ProfilePart:
    key: str
    title: str
    action: str
    path: str | None
    answers: tuple[Answer, ...] = field(default=(), repr=False)
    note: str | None = None


def profile_parts(
    confirmed: Sequence[ConfirmedFact],
    resume: ResumeSummary | None,
    questions: WorkEligibilityQuestions,
    counts: CareerCounts,
    career_path: str,
) -> tuple[ProfilePart, ...]:
    return (
        _about_you(confirmed),
        _resume(resume),
        _work_permission(questions),
        _job_preferences(saved_job_preferences(confirmed)),
        _career(counts, career_path),
    )


def given_answers_parts(given: Sequence[AnswerForAllJobs]) -> tuple[ProfilePart, ...]:
    if not given:
        return ()
    count = sum(one.still_counts for one in given)
    kept = "1 answer is" if count == 1 else f"{count or 'No'} answers are"
    note = f"{kept} used again when another application asks the same."
    return (
        ProfilePart("given-answers", "Your answers to employers", "See", GIVEN_PATH, note=note),
    )


def skills_worth_having(path: str) -> ProfilePart:
    note = "What the jobs that fit you ask for and your profile does not show."
    return ProfilePart("skills", "Skills worth having", "See", path, note=note)


def _change(
    step: SetupStep,
    title: str,
    answers: tuple[Answer, ...] = (),
    *,
    action: str = "Change",
    note: str | None = None,
) -> ProfilePart:
    return ProfilePart(step.key, title, action, Journey.PROFILE.path_of(step), answers, note)


def _about_you(confirmed: Sequence[ConfirmedFact]) -> ProfilePart:
    name = home = phone = None
    for fact in confirmed:
        match fact.value:
            case FullName(name=full_name):
                name = full_name
            case Residence() as residence:
                home = place_words(residence)
            case Phone(number=number):
                phone = _shown_phone(number)
    markets = tuple(MARKET_NAMES[market] for market in chosen_markets(confirmed))
    return _change(
        BASICS,
        "About you",
        (
            _given("Full name", name),
            _given("Where you live", home),
            _given("Phone", phone),
            Answer("Countries to look for jobs in", markets or (NOT_GIVEN,), missing=not markets),
        ),
    )


def _resume(resume: ResumeSummary | None) -> ProfilePart:
    if resume is None:
        return _change(RESUME, "Resume", action="Add", note=RESUME.skip_note)
    return _change(
        RESUME, "Resume", (Answer("File", (resume.file_name,)),), note=state_sentence(resume)
    )


def _work_permission(questions: WorkEligibilityQuestions) -> ProfilePart:
    title = "Work permission"
    if not questions.markets:
        return ProfilePart(
            WORK_ELIGIBILITY.key, title, "Answer", path=None, note=CHOOSE_COUNTRIES_FIRST
        )
    answers: list[Answer] = []
    for market in questions.markets:
        answer = questions.answer_for(market)
        said = (
            (
                "Allowed to work there now"
                if answer.authorized
                else "Not allowed to work there now",
                "Needs visa sponsorship" if answer.needs_sponsorship else "Needs no sponsorship",
            )
            if answer
            else (NOT_ANSWERED,)
        )
        answers.append(Answer(MARKET_NAMES[market], said, missing=answer is None))
    unanswered = all(answer.missing for answer in answers)
    return _change(
        WORK_ELIGIBILITY, title, tuple(answers), action="Answer" if unanswered else "Change"
    )


def _job_preferences(saved: JobPreferences | None) -> ProfilePart:
    title = "Jobs you want"
    if saved is None:
        note = f"{PRODUCT_NAME} does not know yet which jobs to look for."
        return _change(JOB_PREFERENCES, title, action="Add", note=note)
    levels = tuple(name for level, name in LEVEL_NAMES.items() if level in saved.levels)
    workplaces = tuple(name for place, name in WORKPLACE_NAMES.items() if place in saved.workplaces)
    return _change(
        JOB_PREFERENCES,
        title,
        (
            Answer("Roles", saved.roles),
            Answer("Levels", levels or ("Any level",)),
            Answer("How you would work", workplaces),
            Answer("Cities", saved.cities or ("None named",)),
            Answer("Would move for a job", ("Yes" if saved.open_to_relocation else "No",)),
            Answer("Companies to avoid", saved.companies_to_avoid or ("None",)),
        ),
    )


def _career(counts: CareerCounts, path: str) -> ProfilePart:
    title = "Experience, education and skills"
    if not counts.listed:
        note = f"{ADD_YOUR_FACTS}, or add your resume."
        return ProfilePart("career", title, "Add", path, note=note)
    counted = [counted_words(kind, count) for kind, count in counts.confirmed.items()]
    notes = [f"{', '.join(counted)}."] if counted else []
    if counts.waiting:
        notes.append(f"{waiting_sentence(counts.waiting)} to check, read from your resume.")
    action = CHECK_WHAT_WAS_READ if counts.waiting else "Change"
    return ProfilePart("career", title, action, path, note=" ".join(notes))


def counted_words(kind: CareerKind, count: int) -> str:
    one, many = _COUNTED[kind]
    return f"{count} {one if count == 1 else many}"


def _given(label: str, value: str | None) -> Answer:
    return Answer(label, (value or NOT_GIVEN,), missing=value is None)


def _shown_phone(number: str) -> str:
    return phonenumbers.format_number(
        phonenumbers.parse(number), phonenumbers.PhoneNumberFormat.INTERNATIONAL
    )
