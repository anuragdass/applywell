"""Collects the parts of an application form, whatever site it is read from."""

import hashlib

from pydantic import TypeAdapter, ValidationError

from applywell.schemas.application_forms import (
    AnswerKind,
    ApplicationForm,
    Choice,
    FormNotice,
    Question,
    SectionKind,
    UnreadableQuestion,
)
from applywell.schemas.jobs import ExternalId, Platform

_ID: TypeAdapter[str] = TypeAdapter(ExternalId)


class FormParts:
    def __init__(self) -> None:
        self._questions: list[Question] = []
        self._notices: list[FormNotice] = []
        self._unreadable: list[UnreadableQuestion] = []
        self._field_ids: set[str] = set()

    def add(self, question: Question) -> None:
        ids = [question.id, *(alternative.id for alternative in question.alternatives)]
        if len(set(ids)) < len(ids) or not self._field_ids.isdisjoint(ids):
            self.report(
                question.section,
                "the field name repeats an earlier one",
                field_id=question.id,
                label=question.label,
                required=question.required,
            )
            return
        self._field_ids.update(ids)
        self._questions.append(question)

    def add_notice(self, section: SectionKind, heading: str, text: str) -> None:
        if heading or text:
            self._notices.append(FormNotice(section=section, heading=heading or None, text=text))

    def report(
        self,
        section: SectionKind,
        reason: str,
        *,
        field_id: str | None = None,
        label: str | None = None,
        required: bool | None = None,
    ) -> None:
        """A question that cannot be answered here. Unless it is known to be optional, nothing can
        be sent with this form."""
        self._unreadable.append(
            UnreadableQuestion(
                section=section, id=field_id, label=label, required=required, reason=reason
            )
        )

    def as_form(self, platform: Platform, board: str, job_id: str) -> ApplicationForm:
        return ApplicationForm(
            platform=platform,
            board=board,
            job_id=job_id,
            questions=tuple(self._questions),
            notices=tuple(self._notices),
            unreadable=tuple(self._unreadable),
        )


def choice_named(label: str, *, takes_free_text: bool = False) -> Choice:
    # What a form calls a choice can be a whole sentence, longer than an id may be.
    digest = hashlib.sha256(label.encode()).hexdigest()[:16]
    return Choice(id=digest, label=label, takes_free_text=takes_free_text)


def choice_kind(kind: AnswerKind, choices: tuple[Choice, ...]) -> AnswerKind:
    labels = sorted(choice.label.casefold() for choice in choices)
    return "yes_no" if kind == "single_choice" and labels == ["no", "yes"] else kind


def usable_id(value: str) -> str | None:
    try:
        return _ID.validate_python(value)
    except ValidationError:
        return None
