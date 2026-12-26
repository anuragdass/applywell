from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt

from applywell.schemas.profile import Fact
from applywell.schemas.resume_facts import FactPart
from applywell.schemas.stored_resumes import ResumeSummary


class CareerFacts(BaseModel):
    """Each group is in the resume's order; a fact that was corrected or added comes last."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    jobs: tuple[Fact, ...] = Field(repr=False)
    education: tuple[Fact, ...] = Field(repr=False)
    skills: tuple[Fact, ...] = Field(repr=False)
    certifications: tuple[Fact, ...] = Field(repr=False)
    languages: tuple[Fact, ...] = Field(repr=False)
    links: tuple[Fact, ...] = Field(repr=False)
    resume: ResumeSummary | None
    unkept: dict[FactPart, PositiveInt]

    @property
    def waiting_count(self) -> int:
        return sum(1 for fact in self._every_fact() if fact.confirmed_at is None)

    @property
    def certain_ids(self) -> tuple[UUID, ...]:
        """The waiting facts with no doubt, which can be confirmed all at once."""
        return tuple(
            fact.id for fact in self._every_fact() if fact.confirmed_at is None and not fact.doubts
        )

    def _every_fact(self) -> tuple[Fact, ...]:
        return (
            *self.jobs,
            *self.education,
            *self.skills,
            *self.certifications,
            *self.languages,
            *self.links,
        )


class CertainConfirmation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    confirmed: NonNegativeInt
    doubted: NonNegativeInt
    gone: NonNegativeInt
