from typing import Annotated, Final, Literal, Self
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from applywell.schemas.job_boards import JobBoardAddress
from applywell.schemas.jobs import (
    REJECTION_REASON_LENGTH,
    BoardName,
    ExternalId,
    FeedText,
    Platform,
)

type AnswerKind = Literal[
    "short_text",
    "long_text",
    "number",
    "date",
    "single_choice",
    "multiple_choice",
    "yes_no",
    "file",
    "location",
    "education_history",
    "employment_history",
    "consent",
    "hidden",
    "unsupported",
]
type SectionKind = Literal[
    "application",
    "location",
    "education",
    "employment",
    "compliance",
    "demographic",
    "consent",
]

PLATFORMS_TO_APPLY_ON: Final[tuple[Platform, ...]] = ("greenhouse", "lever")
"""Those whose forms can be read and filled in."""


def _storable(text: str) -> str:
    return text.replace("\x00", "\ufffd")


class FormModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class Choice(FormModel):
    id: ExternalId
    label: FeedText
    takes_free_text: bool = False
    declines_to_answer: bool = False


class AnswerField(FormModel):
    id: ExternalId
    kind: AnswerKind
    choices: tuple[Choice, ...] = ()
    accepted_file_types: tuple[FeedText, ...] = ()
    raw_type: FeedText | None = None
    only_country: bool = False
    """Of a place, nothing but the country is asked."""

    @model_validator(mode="after")
    def require_what_the_kind_needs(self) -> Self:
        if (self.kind == "unsupported") != (self.raw_type is not None):
            raise ValueError("only an unsupported field names its raw type")
        if self.kind in ("single_choice", "multiple_choice") and not self.choices:
            raise ValueError("a choice field needs choices")
        if len({choice.id for choice in self.choices}) < len(self.choices):
            raise ValueError("two choices share an id")
        return self


class Question(AnswerField):
    label: FeedText
    description: FeedText = ""
    required: bool
    section: SectionKind
    alternatives: tuple[AnswerField, ...] = ()
    retention_days: int | None = Field(default=None, ge=0)


class FormNotice(FormModel):
    section: SectionKind
    heading: FeedText | None = None
    text: FeedText


class UnreadableQuestion(FormModel):
    section: SectionKind
    id: ExternalId | None
    label: FeedText | None
    required: bool | None
    reason: Annotated[str, AfterValidator(_storable)] = Field(
        min_length=1, max_length=REJECTION_REASON_LENGTH
    )


class ApplicationForm(FormModel):
    platform: Platform
    board: BoardName
    job_id: ExternalId
    questions: tuple[Question, ...]
    notices: tuple[FormNotice, ...]
    unreadable: tuple[UnreadableQuestion, ...]


class FormClaim(FormModel):
    posting_id: UUID
    board: JobBoardAddress
    job_id: ExternalId
    leased_until: AwareDatetime
    attempt: int = Field(ge=1)
