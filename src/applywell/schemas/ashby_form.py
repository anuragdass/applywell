from pydantic import JsonValue

from applywell.schemas.ashby import AshbyModel


class AshbyOption(AshbyModel):
    label: str


class AshbyField(AshbyModel):
    path: str
    title: str
    type: str
    is_deactivated: bool = False
    selectable_values: tuple[AshbyOption, ...] = ()
    location_types: tuple[str, ...] = ()


class AshbyEntry(AshbyModel):
    field: AshbyField
    is_required: bool
    description_html: str | None = None
    is_hidden: bool | None = None


class AshbySection(AshbyModel):
    title: str | None = None
    description_html: str | None = None
    field_entries: tuple[JsonValue, ...]
    is_hidden: bool | None = None


class AshbyForm(AshbyModel):
    sections: tuple[AshbySection, ...]


class AshbyLegalNotice(AshbyModel):
    automated_processing_legal_notice_html: str | None = None


class AshbyApplication(AshbyModel):
    application_form: AshbyForm
    survey_forms: tuple[AshbyForm, ...] | None = None
    application_limit_callout_html: str | None = None
    automated_processing_legal_notice: AshbyLegalNotice | None = None
    should_ask_for_texting_consent: bool = False
    should_ask_for_whats_app_consent: bool = False
    legal_entity_name_for_texting_consent: str | None = None


class AshbyFoundJob(AshbyModel):
    job_posting: AshbyApplication | None


class AshbyFormAnswer(AshbyModel):
    data: AshbyFoundJob
