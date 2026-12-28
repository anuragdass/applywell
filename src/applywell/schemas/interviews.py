"""The questions a person can expect in an interview, and what of their profile answers them."""

from typing import Final, Literal, Self, get_args
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from applywell.schemas.profile import ConfirmedFact
from applywell.schemas.requirements import PostingRequirements

type InterviewState = Literal["asked", "ready", "not_made"]

INTERVIEW_STATES: Final[tuple[InterviewState, ...]] = get_args(InterviewState.__value__)


class InterviewModel(BaseModel):
    model_config = ConfigDict(
        from_attributes=True, frozen=True, extra="forbid", hide_input_in_errors=True
    )


class InterviewQuestion(InterviewModel):
    text: str = Field(min_length=1)
    asked_for: str
    """The words of the job post that it rests on."""
    from_the_profile: tuple[str, ...] = Field(default=(), repr=False)


class Interview(InterviewModel):
    state: InterviewState
    questions: tuple[InterviewQuestion, ...] = Field(default=(), repr=False)

    @model_validator(mode="after")
    def _whole(self) -> Self:
        if bool(self.questions) != (self.state == "ready"):
            raise ValueError("an interview is prepared once it has questions")
        return self


class InterviewClaim(InterviewModel):
    """The right to prepare one interview."""

    account_id: UUID
    posting_id: UUID
    leased_until: AwareDatetime
    attempt: int = Field(ge=1)


class InterviewBasis(InterviewModel):
    title: str
    asked: PostingRequirements | None
    facts: tuple[ConfirmedFact, ...] = Field(repr=False)
