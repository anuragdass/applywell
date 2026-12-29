from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt

from applywell.schemas.career import (
    Achievement,
    CareerKind,
    CareerValue,
    Certification,
    Education,
    Job,
    Language,
    Link,
    Skill,
)
from applywell.schemas.profile import Fact
from applywell.schemas.resume_facts import FactPart
from applywell.schemas.stored_resumes import ResumeSummary


class CareerCounts(BaseModel):
    model_config = ConfigDict(frozen=True)

    listed: NonNegativeInt
    waiting: NonNegativeInt
    confirmed: dict[CareerKind, PositiveInt]
    has_basics: bool


class UnusedText(BaseModel):
    """What a part of the resume says that no kept fact uses."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    heading: str | None = Field(repr=False)
    lines: tuple[str, ...] = Field(repr=False, min_length=1)


class CareerFacts(BaseModel):
    """Each group is in the resume's order; a fact that was corrected or added comes last."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    jobs: tuple[Fact, ...] = Field(repr=False)
    education: tuple[Fact, ...] = Field(repr=False)
    skills: tuple[Fact, ...] = Field(repr=False)
    certifications: tuple[Fact, ...] = Field(repr=False)
    languages: tuple[Fact, ...] = Field(repr=False)
    achievements: tuple[Fact, ...] = Field(repr=False)
    links: tuple[Fact, ...] = Field(repr=False)
    resume: ResumeSummary | None
    unkept: dict[FactPart, PositiveInt]
    unused: tuple[UnusedText, ...] = Field(repr=False)
    from_pictures: bool

    @property
    def waiting_count(self) -> int:
        return sum(1 for fact in self._every_fact() if fact.confirmed_at is None)

    @property
    def certain_ids(self) -> tuple[UUID, ...]:
        """The waiting facts with no doubt, which can be confirmed all at once."""
        return tuple(
            fact.id for fact in self._every_fact() if fact.confirmed_at is None and not fact.doubts
        )

    def value_of(self, fact_id: UUID) -> CareerValue | None:
        return next(
            (
                fact.value
                for fact in self._every_fact()
                if fact.id == fact_id
                and isinstance(
                    fact.value,
                    Job | Education | Skill | Certification | Language | Achievement | Link,
                )
            ),
            None,
        )

    def stated_as(self, value: CareerValue) -> UUID | None:
        """The fact that the person themselves gave exactly this value."""
        return next(
            (
                fact.id
                for fact in self._every_fact()
                if fact.source == "user" and fact.value == value
            ),
            None,
        )

    def _every_fact(self) -> tuple[Fact, ...]:
        return (
            *self.jobs,
            *self.education,
            *self.skills,
            *self.certifications,
            *self.languages,
            *self.achievements,
            *self.links,
        )
