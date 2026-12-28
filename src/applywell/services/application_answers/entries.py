"""The answers of an application as what is entered on its page."""

import re
from collections.abc import Iterator, Mapping, Sequence
from datetime import date
from typing import Final
from uuid import UUID

from applywell.schemas.application_answers import (
    AgreedAnswer,
    Answered,
    ChoiceAnswer,
    HistoryAnswer,
    QuestionOutcome,
    ResumeAnswer,
    TextAnswer,
)
from applywell.schemas.application_forms import ApplicationForm, Question
from applywell.schemas.career import Education, Job
from applywell.schemas.form_entries import (
    ChoiceEntry,
    DateEntry,
    EntryProblem,
    FileEntry,
    FormEntry,
    JobRow,
    JobsEntry,
    PhoneEntry,
    PlaceEntry,
    StudiesEntry,
    StudyRow,
    TextEntry,
    TextForFileEntry,
    TickEntry,
)
from applywell.schemas.profile import ConfirmedFact
from applywell.schemas.resume_facts import PartialDate
from applywell.schemas.resumes import ResumeFormat
from applywell.schemas.stored_resumes import ResumeFile
from applywell.services.application_answers.degree_names import names_of_degree
from applywell.services.places import place_spellings

_MEDIA_TYPES: Final[Mapping[ResumeFormat, str]] = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
# What lists of schools and subjects offer to whoever does not find their own.
_NOT_LISTED: Final = "Other"
_BETWEEN_DIGITS: Final = re.compile(r"[\s().-]")
_WHOLE_NUMBER: Final = re.compile(r"\+\d+")


class ResumeMissingError(Exception):
    pass


def entries_for(
    form: ApplicationForm,
    outcomes: Sequence[QuestionOutcome],
    facts: Sequence[ConfirmedFact],
    resume: ResumeFile | None,
) -> tuple[FormEntry, ...]:
    """In the order of the form, since some questions only appear after the one before."""
    answered = {one.question_id: one for one in outcomes if isinstance(one, Answered)}
    held = {fact.id: fact for fact in facts}
    return tuple(
        entry
        for question in form.questions
        if (answer := answered.get(question.id))
        for entry in _entries(question, answer, held, resume)
    )


def problems_that_matter(
    form: ApplicationForm, problems: Sequence[EntryProblem]
) -> tuple[EntryProblem, ...]:
    """A page need not show every optional question: some depend on another answer."""
    optional = {question.id for question in form.questions if not question.required}
    return tuple(
        problem
        for problem in problems
        if not (problem.obstacle == "not_on_page" and problem.question_id in optional)
    )


def _entries(
    question: Question,
    answer: Answered,
    facts: Mapping[UUID, ConfirmedFact],
    resume: ResumeFile | None,
) -> Iterator[FormEntry]:
    match answer.value:
        case TextAnswer(text=text):
            yield _written(question, text)
        case ChoiceAnswer(choice_ids=chosen, free_text=free_text):
            offered = {choice.id: choice for choice in question.choices}
            yield ChoiceEntry(
                question_id=question.id,
                choices=tuple(offered[one] for one in chosen),
                free_text=free_text,
            )
        case AgreedAnswer():
            yield TickEntry(question_id=question.id)
        case ResumeAnswer():
            if resume is None:
                raise ResumeMissingError("the resume that was to be attached is gone")
            yield FileEntry(
                question_id=question.id,
                name=resume.file_name,
                media_type=_MEDIA_TYPES[resume.format],
                content=resume.content,
            )
        case HistoryAnswer(fact_ids=fact_ids):
            yield from _history(question.id, [facts[one] for one in fact_ids if one in facts])


def _written(question: Question, text: str) -> FormEntry:
    match question.kind:
        case "file":
            return TextForFileEntry(question_id=question.id, text=text)
        case "date":
            return DateEntry(question_id=question.id, day=date.fromisoformat(text))
        case "location":
            return PlaceEntry(question_id=question.id, parts=place_spellings(text))
        case _ if question.id == "phone" and _WHOLE_NUMBER.fullmatch(
            number := _BETWEEN_DIGITS.sub("", text)
        ):
            return PhoneEntry(question_id=question.id, number=number)
        case _:
            return TextEntry(question_id=question.id, text=text)


def _history(question_id: str, facts: Sequence[ConfirmedFact]) -> Iterator[FormEntry]:
    values = [fact.value for fact in facts]
    jobs = [value for value in values if isinstance(value, Job)]
    studies = [value for value in values if isinstance(value, Education)]
    if jobs:
        jobs.sort(key=lambda job: (job.current, _latest(job.start, job.end)), reverse=True)
        yield JobsEntry(question_id=question_id, rows=tuple(map(_job_row, jobs)))
    if studies:
        studies.sort(key=lambda study: _latest(study.start, study.end), reverse=True)
        yield StudiesEntry(question_id=question_id, rows=tuple(map(_study_row, studies)))


def _latest(start: PartialDate | None, end: PartialDate | None) -> tuple[int, int]:
    last = end or start
    return (last.year, last.month or 0) if last else (0, 0)


def _job_row(job: Job) -> JobRow:
    return JobRow(
        employer=job.employer, title=job.title, start=job.start, end=job.end, current=job.current
    )


def _study_row(study: Education) -> StudyRow:
    return StudyRow(
        schools=_or_not_listed(study.institution),
        degrees=names_of_degree(study.degree) if study.degree else (),
        disciplines=_or_not_listed(study.field),
        start=study.start,
        end=study.end,
    )


def _or_not_listed(name: str | None) -> tuple[str, ...]:
    return (name, _NOT_LISTED) if name else ()
