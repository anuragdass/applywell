from datetime import UTC, datetime
from uuid import uuid4

from applywell.schemas.application_forms import (
    AnswerKind,
    ApplicationForm,
    Choice,
    Question,
)
from applywell.schemas.profile import ConfirmedFact, FactValue
from applywell.schemas.resumes import ResumeFormat
from applywell.services.application_answers import Applicant

NOW = datetime(2026, 3, 1, tzinfo=UTC)
YES_NO = (Choice(id="1", label="Yes"), Choice(id="0", label="No"))


def fact(value: FactValue) -> ConfirmedFact:
    return ConfirmedFact(
        id=uuid4(),
        value=value,
        source="user",
        evidence=None,
        doubts=(),
        confirmed_at=NOW,
        created_at=NOW,
        updated_at=NOW,
    )


def applicant(*facts: ConfirmedFact, resume: ResumeFormat | None = "pdf") -> Applicant:
    return Applicant(email="robin@example.com", resume_format=resume, facts=facts)


def asked(
    label: str, kind: AnswerKind = "short_text", *, required: bool = True, field: str = "question_1"
) -> Question:
    return Question(
        id=field,
        kind=kind,
        label=label,
        required=required,
        section="application",
        choices=YES_NO if kind == "yes_no" else (),
        raw_type="input_new" if kind == "unsupported" else None,
    )


def form(*questions: Question) -> ApplicationForm:
    return ApplicationForm(
        platform="greenhouse",
        board="example-orchard",
        job_id="101",
        questions=questions,
        notices=(),
        unreadable=(),
    )
