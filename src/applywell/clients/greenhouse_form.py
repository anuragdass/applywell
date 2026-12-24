from collections.abc import Iterator, Sequence
from typing import NamedTuple

from pydantic import JsonValue, TypeAdapter, ValidationError

from applywell.clients.html_text import UnreadableMarkupError, html_to_text
from applywell.clients.job_feed import FeedResponseInvalidError, rejection_reason
from applywell.schemas.application_forms import (
    AnswerField,
    AnswerKind,
    ApplicationForm,
    Choice,
    FormNotice,
    Question,
    SectionKind,
    UnreadableQuestion,
)
from applywell.schemas.greenhouse import (
    GreenhouseAnswerOption,
    GreenhouseApplication,
    GreenhouseDataCompliance,
    GreenhouseDemographicQuestion,
    GreenhouseField,
    GreenhouseQuestion,
    GreenhouseValue,
)
from applywell.schemas.jobs import ExternalId, FeedText

_KINDS: dict[str, AnswerKind] = {
    "input_text": "short_text",
    "textarea": "long_text",
    "input_file": "file",
    "input_hidden": "hidden",
    "multi_value_single_select": "single_choice",
    "multi_value_multi_select": "multiple_choice",
}
_VALUES: TypeAdapter[tuple[GreenhouseValue, ...]] = TypeAdapter(tuple[GreenhouseValue, ...])
_ANSWER_OPTIONS: TypeAdapter[tuple[GreenhouseAnswerOption, ...]] = TypeAdapter(
    tuple[GreenhouseAnswerOption, ...]
)
_ID: TypeAdapter[str] = TypeAdapter(ExternalId)
_TEXT: TypeAdapter[str] = TypeAdapter(FeedText)


class _History(NamedTuple):
    section: SectionKind
    field_id: str
    label: str
    kind: AnswerKind


_OUR_WORDS = (
    "This is Applywell's summary, not the employer's words. The employer's own notice applies."
)


_EDUCATION = _History("education", "educations", "Education", "education_history")
_EMPLOYMENT = _History("employment", "employments", "Employment", "employment_history")


def parse_application_form(body: bytes, *, board: str, job_id: str) -> ApplicationForm:
    try:
        response = GreenhouseApplication.model_validate_json(body)
    except ValidationError as error:
        raise FeedResponseInvalidError("the response is not a Greenhouse job form") from error
    if response.id != int(job_id):
        raise FeedResponseInvalidError("the response describes another job")
    form = _FormBuilder()
    form.add_unknown_parts(response.__pydantic_extra__)
    form.add_questions("application", response.questions)
    form.add_questions("location", response.location_questions or ())
    form.add_history(_EDUCATION, response.education)
    form.add_history(_EMPLOYMENT, response.employment)
    for block in response.compliance or ():
        form.add_unknown_block_keys(block.__pydantic_extra__)
        form.add_notice("compliance", None, block.description, entity_escaped=True)
        form.add_questions("compliance", block.questions or ())
    if demographics := response.demographic_questions:
        form.add_notice("demographic", demographics.header, demographics.description)
        form.add_demographic_questions(demographics.questions)
    for rules in response.data_compliance or ():
        form.add_consents(rules)
    form.add_notice("application", None, response.ai_disclaimer)
    return ApplicationForm(
        platform="greenhouse",
        board=board,
        job_id=job_id,
        questions=tuple(form.questions),
        notices=tuple(form.notices),
        unreadable=tuple(form.unreadable),
    )


class _FormBuilder:
    def __init__(self) -> None:
        self.questions: list[Question] = []
        self.notices: list[FormNotice] = []
        self.unreadable: list[UnreadableQuestion] = []
        self._field_ids: set[str] = set()

    def add_questions(self, section: SectionKind, items: Sequence[JsonValue]) -> None:
        for item in items:
            try:
                question = _question(section, GreenhouseQuestion.model_validate(item))
            except (ValidationError, UnreadableMarkupError) as error:
                self._reject(section, item, _reason(error))
                continue
            self._add(question, item)

    def add_demographic_questions(self, items: Sequence[JsonValue]) -> None:
        for item in items:
            try:
                question = _demographic_question(GreenhouseDemographicQuestion.model_validate(item))
            except (ValidationError, UnreadableMarkupError) as error:
                self._reject("demographic", item, _reason(error))
                continue
            self._add(question, item)

    def add_history(self, history: _History, setting: str | None) -> None:
        if setting is None:
            return
        section = history.section
        if setting not in (f"{section}_required", f"{section}_optional"):
            self._reject(
                section,
                {"id": history.field_id, "label": history.label},
                f"{section}: the setting is not one that is known",
            )
            return
        question = Question(
            id=history.field_id,
            kind=history.kind,
            label=history.label,
            required=setting.endswith("_required"),
            section=section,
        )
        self._add(question, question.model_dump(mode="json"))

    def add_unknown_parts(self, parts: dict[str, JsonValue]) -> None:
        for key, value in parts.items():
            if _asks_something(value):
                self._report_unknown("application", key)

    def add_unknown_block_keys(self, keys: dict[str, JsonValue]) -> None:
        for key, value in keys.items():
            if value:
                self._report_unknown("compliance", key)

    def add_consents(self, rules: GreenhouseDataCompliance) -> None:
        for key, value in rules.__pydantic_extra__.items():
            if value is True:
                self._report_unknown("consent", key)
        for question in _consents(rules):
            self._add(question, question.model_dump(mode="json"))

    def add_notice(
        self,
        section: SectionKind,
        heading: str | None,
        markup: str | None,
        *,
        entity_escaped: bool = False,
    ) -> None:
        try:
            title = html_to_text(heading or "")
            text = html_to_text(markup or "", entity_escaped=entity_escaped)
            if title or text:
                self.notices.append(FormNotice(section=section, heading=title or None, text=text))
        except (ValidationError, UnreadableMarkupError) as error:
            self._reject(section, {}, _reason(error))

    def _add(self, question: Question, item: JsonValue) -> None:
        ids = [question.id, *(alternative.id for alternative in question.alternatives)]
        if len(set(ids)) < len(ids) or not self._field_ids.isdisjoint(ids):
            self._reject(question.section, item, "the field name repeats an earlier one")
            return
        self._field_ids.update(ids)
        self.questions.append(question)

    def _report_unknown(self, section: SectionKind, key: str) -> None:
        self._reject(section, {}, f"{key[:80]}: a part of the form that is not known")

    def _reject(self, section: SectionKind, item: JsonValue, reason: str) -> None:
        seen = item if isinstance(item, dict) else {}
        required = seen.get("required")
        self.unreadable.append(
            UnreadableQuestion(
                section=section,
                id=_first_field_name(seen.get("fields")) or _glimpse_id(seen.get("id")),
                label=_glimpse_label(seen.get("label")),
                required=required if isinstance(required, bool) else None,
                reason=reason,
            )
        )


def _asks_something(value: JsonValue) -> bool:
    if isinstance(value, str):
        return value.endswith(("_required", "_optional"))
    items = value if isinstance(value, list) else [value]
    shapes = {"fields", "questions", "answer_options"}
    return any(isinstance(item, dict) and not shapes.isdisjoint(item) for item in items)


def _question(section: SectionKind, source: GreenhouseQuestion) -> Question:
    primary, *others = (_answer_field(section, field) for field in source.fields)
    return Question(
        **dict(primary),
        label=html_to_text(source.label),
        description=html_to_text(source.description or ""),
        required=source.required,
        section=section,
        alternatives=tuple(others),
    )


def _answer_field(section: SectionKind, field: GreenhouseField) -> AnswerField:
    kind = _KINDS.get(field.type)
    if kind is None:
        return AnswerField(id=field.name, kind="unsupported", raw_type=field.type)
    if section == "location" and field.name == "location" and kind == "short_text":
        return AnswerField(id=field.name, kind="location")
    if kind not in ("single_choice", "multiple_choice"):
        return AnswerField(id=field.name, kind=kind)
    choices = tuple(
        Choice(id=str(value.value), label=_choice_label(value.label))
        for value in _VALUES.validate_python(field.values)
    )
    return AnswerField(id=field.name, kind=_narrowed(kind, choices), choices=choices)


def _demographic_question(source: GreenhouseDemographicQuestion) -> Question:
    return Question(
        **dict(_demographic_answer(source)),
        label=html_to_text(source.label),
        description=html_to_text(source.description or ""),
        required=bool(source.required),
        section="demographic",
    )


def _demographic_answer(source: GreenhouseDemographicQuestion) -> AnswerField:
    field_id = str(source.id)
    kind = _KINDS.get(source.type)
    if kind not in ("single_choice", "multiple_choice"):
        return AnswerField(id=field_id, kind="unsupported", raw_type=source.type)
    choices = tuple(
        Choice(
            id=str(option.id),
            label=_choice_label(option.label),
            takes_free_text=option.free_form,
            declines_to_answer=option.decline_to_answer,
        )
        for option in _ANSWER_OPTIONS.validate_python(source.answer_options)
    )
    return AnswerField(id=field_id, kind=_narrowed(kind, choices), choices=choices)


def _choice_label(markup: str) -> str:
    label = html_to_text(markup)
    if markup.strip() and not label:
        raise UnreadableMarkupError("a choice label would be lost")
    return label


def _narrowed(kind: AnswerKind, choices: tuple[Choice, ...]) -> AnswerKind:
    labels = sorted(choice.label.casefold() for choice in choices)
    return "yes_no" if kind == "single_choice" and labels == ["no", "yes"] else kind


def _consents(rules: GreenhouseDataCompliance) -> Iterator[Question]:
    separate = (
        (
            rules.requires_processing_consent,
            "gdpr_processing_consent_given",
            "Let the employer use your data to consider you for a job",
        ),
        (
            rules.requires_retention_consent,
            "gdpr_retention_consent_given",
            "Let the employer keep your data to consider you for a job",
        ),
    )
    wanted = [(field_id, label) for required, field_id, label in separate if required]
    if not wanted and rules.requires_consent:
        wanted = [
            (
                "gdpr_consent_given",
                "Let the employer collect, keep and use your data to consider you for a job",
            )
        ]
    for field_id, label in wanted:
        yield Question(
            id=field_id,
            kind="consent",
            label=label,
            description=_OUR_WORDS,
            required=True,
            section="consent",
            retention_days=rules.retention_period,
        )
    if rules.demographic_data_consent_applies:
        yield Question(
            id="gdpr_demographic_data_consent_given",
            kind="consent",
            label=(
                "Let the employer collect, keep and use your answers to its demographic "
                "questions (questions about who you are)"
            ),
            description=f"You need this if you answer any demographic question. {_OUR_WORDS}",
            required=False,
            section="consent",
            retention_days=rules.retention_period,
        )


def _reason(error: ValidationError | UnreadableMarkupError) -> str:
    return rejection_reason(error, subject="question")


def _first_field_name(fields: JsonValue) -> str | None:
    match fields:
        case [{"name": name}, *_]:
            return _glimpse_id(name)
        case _:
            return None


def _glimpse_id(value: JsonValue) -> str | None:
    try:
        return _ID.validate_python(str(value) if isinstance(value, int) else value)
    except ValidationError:
        return None


def _glimpse_label(value: JsonValue) -> str | None:
    try:
        return html_to_text(_TEXT.validate_python(value))
    except ValidationError, UnreadableMarkupError:
        return None
