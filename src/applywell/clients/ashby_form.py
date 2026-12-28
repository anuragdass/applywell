"""The questions of an Ashby job, as its application page loads them."""

from collections.abc import Iterator, Mapping
from typing import Final

from pydantic import JsonValue, ValidationError

from applywell.clients.form_parts import FormParts, choice_kind, choice_named, usable_id
from applywell.clients.html_text import html_to_text
from applywell.clients.job_feed import (
    FeedResponseInvalidError,
    JobNotFoundError,
    rejection_reason,
)
from applywell.schemas.application_forms import (
    AnswerField,
    AnswerKind,
    ApplicationForm,
    Question,
    SectionKind,
)
from applywell.schemas.ashby_form import (
    AshbyApplication,
    AshbyEntry,
    AshbyField,
    AshbyForm,
    AshbyFormAnswer,
    AshbySection,
)

FORM_QUERY: Final = """
query ApiJobPosting($organizationHostedJobsPageName: String!, $jobPostingId: String!) {
  jobPosting(
    organizationHostedJobsPageName: $organizationHostedJobsPageName
    jobPostingId: $jobPostingId
  ) {
    applicationLimitCalloutHtml
    automatedProcessingLegalNotice { automatedProcessingLegalNoticeHtml }
    shouldAskForTextingConsent
    shouldAskForWhatsAppConsent
    legalEntityNameForTextingConsent
    applicationForm { ...Questions }
    surveyForms { ...Questions }
  }
}
fragment Questions on FormRender {
  sections {
    title
    descriptionHtml
    isHidden
    fieldEntries { field isRequired descriptionHtml isHidden }
  }
}
"""
TEXTING_CONSENT: Final = "smsConsent"
WHATSAPP_CONSENT: Final = "whatsAppConsent"
_KINDS: Final[Mapping[str, AnswerKind]] = {
    "String": "short_text",
    "Email": "short_text",
    "Phone": "short_text",
    "Url": "short_text",
    "LongText": "long_text",
    "Number": "number",
    "Date": "date",
    "Boolean": "yes_no",
    "ValueSelect": "single_choice",
    "MultiValueSelect": "multiple_choice",
    "File": "file",
    "Location": "location",
}
_EQUAL_OPPORTUNITY: Final = "_systemfield_eeoc_"
_YES_NO: Final = (choice_named("Yes"), choice_named("No"))


def parse_application_form(body: bytes, *, board: str, job_id: str) -> ApplicationForm:
    try:
        found = AshbyFormAnswer.model_validate_json(body).data.job_posting
    except ValidationError as error:
        raise FeedResponseInvalidError("the response is not an Ashby application form") from error
    if found is None:
        raise JobNotFoundError("the job does not exist or is closed")
    parts = FormParts()
    parts.add_notice("application", "", html_to_text(found.application_limit_callout_html or ""))
    _add_form(parts, found.application_form, "application")
    for question in _consents(found):
        parts.add(question)
    for survey in found.survey_forms or ():
        _add_form(parts, survey, "demographic")
    if notice := found.automated_processing_legal_notice:
        text = html_to_text(notice.automated_processing_legal_notice_html or "")
        parts.add_notice("consent", "", text)
    return parts.as_form("ashby", board, job_id)


def _add_form(parts: FormParts, form: AshbyForm, kind: SectionKind) -> None:
    for section in form.sections:
        parts.add_notice(
            kind,
            (section.title or "").strip() if section.description_html else "",
            html_to_text(section.description_html or ""),
        )
        for item in section.field_entries:
            _add(parts, item, section, kind)


def _add(parts: FormParts, item: JsonValue, section: AshbySection, kind: SectionKind) -> None:
    try:
        entry = AshbyEntry.model_validate(item)
    except ValidationError as error:
        parts.report(kind, rejection_reason(error, subject="question"))
        return
    field = entry.field
    try:
        parts.add(_question(entry, kind, hidden=bool(section.is_hidden or entry.is_hidden)))
    except ValidationError as error:
        parts.report(
            kind,
            rejection_reason(error, subject="question"),
            field_id=usable_id(field.path),
            label=field.title.strip() or None,
            required=entry.is_required,
        )


def _question(entry: AshbyEntry, kind: SectionKind, *, hidden: bool) -> Question:
    field = entry.field
    answer = (
        AnswerField(id=field.path, kind="hidden")
        if hidden or field.is_deactivated
        else _answer_field(field)
    )
    return Question(
        **dict(answer),
        label=field.title.strip(),
        description=html_to_text(entry.description_html or ""),
        required=entry.is_required,
        section="compliance" if field.path.startswith(_EQUAL_OPPORTUNITY) else kind,
    )


def _answer_field(field: AshbyField) -> AnswerField:
    kind = _KINDS.get(field.type)
    match kind:
        case None:
            return AnswerField(id=field.path, kind="unsupported", raw_type=field.type)
        case "yes_no":
            return AnswerField(id=field.path, kind=kind, choices=_YES_NO)
        case "single_choice" | "multiple_choice":
            labels = (html_to_text(one.label) for one in field.selectable_values)
            choices = tuple(map(choice_named, labels))
            return AnswerField(id=field.path, kind=choice_kind(kind, choices), choices=choices)
        case "location":
            only_country = field.location_types == ("Country",)
            return AnswerField(id=field.path, kind=kind, only_country=only_country)
        case _:
            return AnswerField(id=field.path, kind=kind)


def _consents(found: AshbyApplication) -> Iterator[Question]:
    company = found.legal_entity_name_for_texting_consent or "the employer"
    for asked, name, means in (
        (found.should_ask_for_texting_consent, TEXTING_CONSENT, "SMS text"),
        (found.should_ask_for_whats_app_consent, WHATSAPP_CONSENT, "WhatsApp"),
    ):
        if asked:
            yield Question(
                id=name,
                kind="yes_no",
                choices=_YES_NO,
                label=f"I consent to {means} messages about my application from {company}",
                required=False,
                section="consent",
            )
