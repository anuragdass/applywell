from pydantic import AliasChoices, Field, JsonValue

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


class AshbySavedField(AshbyModel):
    path: str | None = None
    text: str | None = None


class AshbyRequest(AshbyModel):
    """What the page asks its server for, of which only this much is looked at."""

    variables: AshbySavedField


class AshbyErrorDetails(AshbyModel):
    ashby_error_type: str | None = None


class AshbyError(AshbyModel):
    extensions: AshbyErrorDetails = AshbyErrorDetails()


class AshbyReply(AshbyModel):
    errors: tuple[AshbyError, ...] = ()


class AshbyFormError(AshbyModel):
    message: str
    field_entry_id: str | None = None


class AshbyAskedField(AshbyModel):
    path: str
    title: str


class AshbyAskedEntry(AshbyModel):
    id: str
    field: AshbyAskedField


class AshbyAskedSection(AshbyModel):
    field_entries: tuple[AshbyAskedEntry, ...]


class AshbyFormResult(AshbyModel):
    """The form comes back with its errors when it was not accepted."""

    typename: str = Field(alias="__typename")
    form_errors: tuple[AshbyFormError, ...] = ()
    sections: tuple[AshbyAskedSection, ...] = ()


class AshbyMessages(AshbyModel):
    block_message_for_candidate_html: str | None = None


class AshbySubmission(AshbyModel):
    application_form_result: AshbyFormResult
    survey_form_results: tuple[AshbyFormResult, ...] = ()
    messages: AshbyMessages | None = None


class AshbySubmitted(AshbyModel):
    submission: AshbySubmission = Field(
        validation_alias=AliasChoices("submitApplicationFormAction", "submitMultipleFormsAction")
    )


class AshbySubmissionReply(AshbyReply):
    data: AshbySubmitted | None = None
