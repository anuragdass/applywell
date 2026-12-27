"""What one posting asks of an applicant, as far as its own words prove it."""

from enum import StrEnum
from typing import Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

type RequirementKind = Literal[
    "skill", "experience", "education", "certificate", "language", "eligibility", "other"
]
type Strength = Literal["must", "nice", "unclear", "used"]
"""`used` is a name that only the duties speak of."""
type DropReason = Literal[
    "no_name",
    "wrong_lines",
    "name_too_long",
    "not_on_lines",
    "not_a_thing",
    "not_asked",
    "unproven_years",
]

REQUIREMENT_EVIDENCE_LENGTH = 300


class RequirementModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class Alternative(RequirementModel):
    name: str | None = Field(min_length=1)
    """As the posting writes it. None means experience in general: a number of years and no
    subject."""
    years: float | None
    """The fewest years asked of this one; another alternative may ask none."""


class Requirement(RequirementModel):
    kind: RequirementKind
    strength: Strength
    any_of: tuple[Alternative, ...] = Field(min_length=1)
    """Any one of them satisfies the requirement."""
    others_accepted: bool
    """The posting also accepts things that it does not name, such as "or similar"."""
    evidence: str = Field(min_length=1, max_length=REQUIREMENT_EVIDENCE_LENGTH)

    @model_validator(mode="after")
    def _only_experience_goes_unnamed(self) -> Self:
        unnamed = [one for one in self.any_of if one.name is None]
        if unnamed and (
            len(self.any_of) > 1 or self.kind != "experience" or unnamed[0].years is None
        ):
            raise ValueError("only years of experience can be asked without a name")
        return self


class DroppedRequirement(RequirementModel):
    kind: RequirementKind
    reason: DropReason
    evidence: str | None = Field(default=None, max_length=REQUIREMENT_EVIDENCE_LENGTH)
    """The line that asks for something whose name could not be proven."""


class PostingRequirements(RequirementModel):
    requirements: tuple[Requirement, ...]
    dropped: tuple[DroppedRequirement, ...]
    instructions_found: bool
    partly_read: bool
    """Only the headed lists were short enough to read; requirements in other places are missing."""


class PostingReadingFailure(StrEnum):
    TOO_LONG = "too_long"
    NOT_ENGLISH = "not_english"
    AI_UNUSABLE = "ai_unusable"
    INTERRUPTED_TOO_OFTEN = "interrupted_too_often"
    READING_TIMED_OUT = "reading_timed_out"
    INTERNAL_ERROR = "internal_error"


POSTING_READING_FAILURES: tuple[PostingReadingFailure, ...] = tuple(PostingReadingFailure)


class PostingClaim(RequirementModel):
    """The right to read one text, which other postings may share."""

    posting_id: UUID
    text_key: str
    title: str = Field(repr=False)
    description: str = Field(repr=False)
    leased_until: AwareDatetime
    attempt: int = Field(ge=1)
