"""What the pages say about the resume that goes with an application, and the changes to check."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from itertools import groupby
from typing import Final, Literal
from uuid import UUID

from pydantic import BaseModel

from applywell.schemas.career import Job, Skill
from applywell.schemas.fitted_resumes import FittingState
from applywell.schemas.tailoring import Tailoring
from applywell.services.application_standing import Standing, standing_of
from applywell.services.applications import ApplicationView
from applywell.services.resume_choice import FittedView
from applywell.web.application_paths import resume_choice_path, resume_file_path
from applywell.web.hidden_characters import clean_text
from applywell.web.reason import ReasonLink

type ResumeAction = Literal["fit", "use", "uploaded"]


class ResumeChoiceForm(BaseModel):
    action: ResumeAction
    seen: str = ""
    reworded: frozenset[int] = frozenset()


@dataclass(frozen=True)
class GoingResume:
    """The one that goes with an application, in the list of its answers."""

    name: str = field(repr=False)
    source: str


@dataclass(frozen=True)
class ResumeChoice:
    action: ResumeAction
    label: str


@dataclass(frozen=True)
class ResumePart:
    words: str
    link: ReasonLink | None = None
    choice: ResumeChoice | None = None


@dataclass(frozen=True)
class ShownRewording:
    place: int
    job: str = field(repr=False)
    before: str = field(repr=False)
    after: str = field(repr=False)
    wanted: bool


@dataclass(frozen=True)
class FirstPoints:
    job: str = field(repr=False)
    points: tuple[str, ...] = field(repr=False)


@dataclass(frozen=True)
class ResumeChanges:
    rewordings: tuple[ShownRewording, ...]
    first_skills: tuple[str, ...]
    first_points: tuple[FirstPoints, ...]


UPLOADED_RESUME: Final = GoingResume("Your resume", "The resume you uploaded")
_WRITTEN: Final = "Written from your profile for this job"
_FIT: Final = ResumeChoice("fit", "Fit my resume to this job")
_TRY_AGAIN: Final = ResumeChoice("fit", "Try again")
_USE_UPLOADED: Final = ResumeChoice("uploaded", "Use the resume I uploaded")
_UPLOADED_GOES: Final = "The resume you uploaded goes with this application."
_FITTED_AGAIN: Final = (
    "A resume was fitted to this job. It is made again where your profile has changed, and you can "
    "look at it here once that is done."
)
_WITHOUT_ONE: Final[Mapping[FittingState, tuple[str, ResumeChoice | None]]] = {
    "asked": (
        "Your resume is being fitted to this job. You check it here before it is used.",
        _USE_UPLOADED,
    ),
    "nothing_to_change": (
        f"There was nothing to change in your resume for this job. {_UPLOADED_GOES}",
        None,
    ),
    "not_writable": (
        "A new resume cannot be made, because your profile uses letters that cannot be written "
        f"in it yet. {_UPLOADED_GOES}",
        None,
    ),
    "not_made": (f"Your resume could not be fitted to this job. {_UPLOADED_GOES}", _TRY_AGAIN),
}


def resume_that_goes(view: ApplicationView) -> GoingResume:
    if view.written_resume:
        return GoingResume(clean_text(view.sent_resume or "") or UPLOADED_RESUME.name, _WRITTEN)
    if view.sent_resume:
        return GoingResume(clean_text(view.sent_resume), UPLOADED_RESUME.source)
    if view.fitted and view.fitted.state == "in_use":
        return GoingResume("Your resume, fitted to this job", _WRITTEN)
    return UPLOADED_RESUME


def resume_part(view: ApplicationView, *, can_change: bool) -> ResumePart | None:
    if view.written_resume:
        words = "A resume fitted to this job went with this application."
        file_path = resume_file_path(view.wanted)
        return ResumePart(words, ReasonLink(words="Download the resume (PDF)", path=file_path))
    if not can_change:
        return None
    if view.fitted is None:
        return ResumePart(_UPLOADED_GOES, choice=_FIT) if view.can_fit_the_resume else None
    return _fitted_part(view, view.fitted.state)


def _fitted_part(view: ApplicationView, state: FittingState) -> ResumePart:
    to_check = resume_choice_path(view.wanted)
    match state:
        case "to_check" | "in_use" if standing_of(view.wanted) is Standing.PREPARING:
            return ResumePart(_FITTED_AGAIN)
        case "to_check":
            words = "A resume fitted to this job is ready. It is used only if you choose it."
            return ResumePart(words, ReasonLink(words="Check what changed", path=to_check))
        case "in_use":
            words = "Your resume, fitted to this job, goes with this application."
            return ResumePart(words, ReasonLink(words="See or change it", path=to_check))
        case _:
            words, choice = _WITHOUT_ONE[state]
            can_choose = choice is not _TRY_AGAIN or view.can_fit_the_resume
            return ResumePart(words, choice=choice if can_choose else None)


def resume_changes(view: FittedView, tailoring: Tailoring) -> ResumeChanges:
    jobs = {fact.id: _job_words(fact.value) for fact in view.facts if isinstance(fact.value, Job)}
    skills = {fact.id: fact.value.name for fact in view.facts if isinstance(fact.value, Skill)}
    return ResumeChanges(
        rewordings=tuple(
            ShownRewording(
                place=place,
                job=jobs[one.job_id],
                before=clean_text(one.original),
                after=clean_text(one.text),
                wanted=one.wanted,
            )
            for place, one in enumerate(tailoring.rewordings)
        ),
        first_skills=tuple(clean_text(skills[one]) for one in tailoring.first_skills),
        first_points=tuple(_first_points(tailoring, jobs)),
    )


def _first_points(tailoring: Tailoring, jobs: Mapping[UUID, str]) -> list[FirstPoints]:
    by_job = sorted(tailoring.first_points, key=lambda one: list(jobs).index(one[0]))
    return [
        FirstPoints(jobs[job_id], tuple(clean_text(text) for _, text in points))
        for job_id, points in groupby(by_job, key=lambda one: one[0])
    ]


def _job_words(job: Job) -> str:
    return clean_text(" at ".join(filter(None, (job.title, job.employer))))
