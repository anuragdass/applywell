from typing import Annotated, Final, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

type Requirement = Literal["required", "preferred", "unknown"]
type ExperienceState = Literal["decided", "unclear", "none_stated"]

MOST_YEARS = 50
EVIDENCE_LENGTH = 200
SUBJECT_LENGTH = 80
MOST_UNREAD = 10
EXPERIENCE_STATES: Final[tuple[ExperienceState, ...]] = get_args(ExperienceState.__value__)
NOT_READ: Final = "unread"


class ExperienceModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class ExperienceDemand(ExperienceModel):
    minimum_years: float = Field(ge=0, le=MOST_YEARS)
    maximum_years: float | None = Field(ge=0, le=MOST_YEARS)
    requirement: Requirement
    subject: str | None = Field(min_length=1, max_length=SUBJECT_LENGTH)
    evidence: str = Field(min_length=1, max_length=EVIDENCE_LENGTH)
    alternative_group: int | None = Field(ge=0)
    """Demands with the same number are different ways to meet one demand."""

    @model_validator(mode="after")
    def _the_range_runs_upwards(self) -> Self:
        if self.maximum_years is not None and self.maximum_years < self.minimum_years:
            raise ValueError("the most years asked for is below the fewest")
        return self


class ExperienceAsked(ExperienceModel):
    demands: tuple[ExperienceDemand, ...]
    deciding: ExperienceDemand | None
    unread_sentences: tuple[
        Annotated[str, Field(min_length=1, max_length=EVIDENCE_LENGTH)], ...
    ] = Field(max_length=MOST_UNREAD)

    @property
    def state(self) -> ExperienceState:
        """Only "none_stated" says the post asks for no years; "unclear" is for a closer reading."""
        if self.deciding:
            return "decided"
        unsure = any(demand.requirement == "unknown" for demand in self.demands)
        return "unclear" if unsure or self.unread_sentences else "none_stated"

    @model_validator(mode="after")
    def _a_required_demand_decides(self) -> Self:
        if self.deciding is not None and self.deciding not in self.demands:
            raise ValueError("the deciding demand is not one of the demands")
        if self.deciding is not None and self.deciding.requirement == "preferred":
            raise ValueError("a preferred demand cannot decide")
        return self


class PostingExperience(ExperienceModel):
    """What is kept of the reading of a posting; the rest is read again from its one description."""

    state: ExperienceState
    minimum_years: float | None = Field(ge=0, le=MOST_YEARS)
    evidence: str | None = Field(min_length=1, max_length=EVIDENCE_LENGTH)

    @classmethod
    def from_asked(cls, asked: ExperienceAsked) -> Self:
        deciding = asked.deciding
        return cls(
            state=asked.state,
            minimum_years=deciding.minimum_years if deciding else None,
            evidence=deciding.evidence if deciding else None,
        )

    @model_validator(mode="after")
    def _a_figure_and_its_words_exactly_when_decided(self) -> Self:
        decided = self.state == "decided"
        if (self.minimum_years is not None) != decided or (self.evidence is not None) != decided:
            raise ValueError("a figure and its words belong to a decided reading only")
        return self
