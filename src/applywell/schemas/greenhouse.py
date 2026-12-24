from typing import Annotated

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    StrictInt,
    StrictStr,
    StringConstraints,
)

from applywell.schemas.jobs import HttpsUrl, NumericId

GreenhouseBoardName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]+$", max_length=100)]
GreenhouseJobId = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,17}$")]


class GreenhouseModel(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)


class GreenhouseLocation(GreenhouseModel):
    name: str | None = None


class GreenhouseJob(GreenhouseModel):
    id: NumericId
    title: str
    absolute_url: HttpsUrl
    location: GreenhouseLocation | None = None
    company_name: str | None = None
    content: str | None = None
    first_published: AwareDatetime | None = None
    updated_at: AwareDatetime | None = None


class GreenhouseBoard(GreenhouseModel):
    jobs: tuple[JsonValue, ...]


class GreenhouseOpenModel(GreenhouseModel):
    model_config = ConfigDict(extra="allow")

    __pydantic_extra__: dict[str, JsonValue]


class GreenhouseValue(GreenhouseModel):
    value: StrictInt | StrictStr
    label: str


class GreenhouseField(GreenhouseModel):
    name: str
    type: str
    values: JsonValue = None


class GreenhouseQuestion(GreenhouseModel):
    label: str
    required: StrictBool
    description: str | None = None
    fields: tuple[GreenhouseField, ...] = Field(min_length=1)


class GreenhouseAnswerOption(GreenhouseModel):
    id: NumericId
    label: str
    free_form: StrictBool = False
    decline_to_answer: StrictBool = False


class GreenhouseDemographicQuestion(GreenhouseModel):
    id: NumericId
    label: str
    required: StrictBool | None
    type: str
    description: str | None = None
    answer_options: JsonValue = None


class GreenhouseDemographics(GreenhouseModel):
    header: str | None = None
    description: str | None = None
    questions: tuple[JsonValue, ...]


class GreenhouseComplianceBlock(GreenhouseOpenModel):
    type: str | None = None
    description: str | None = None
    questions: tuple[JsonValue, ...] | None = None


class GreenhouseDataCompliance(GreenhouseOpenModel):
    requires_consent: StrictBool = False
    requires_processing_consent: StrictBool = False
    requires_retention_consent: StrictBool = False
    demographic_data_consent_applies: StrictBool = False
    retention_period: NumericId | None = None


class GreenhouseApplication(GreenhouseOpenModel):
    id: NumericId
    questions: tuple[JsonValue, ...]
    location_questions: tuple[JsonValue, ...] | None = None
    education: str | None = None
    employment: str | None = None
    compliance: tuple[GreenhouseComplianceBlock, ...] | None = None
    demographic_questions: GreenhouseDemographics | None = None
    data_compliance: tuple[GreenhouseDataCompliance, ...] | None = None
    ai_disclaimer: str | None = None
