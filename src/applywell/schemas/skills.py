"""Skills as they are searched for in job postings. A skill name is personal data."""

from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from applywell.schemas.open_jobs import SpellingGroup, WordSet

# unproven: a posting with these words does not prove the skill. unreadable: nothing to search.
type SkillState = Literal["searchable", "unproven", "unreadable"]


class SkillSpellings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    group: tuple[SpellingGroup, ...] = Field(min_length=1)
    known: tuple[str, ...] = Field(min_length=1)


class SkillSearch(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    names: tuple[str, ...] = Field(min_length=1, repr=False)
    state: SkillState
    spellings: tuple[WordSet, ...] = Field(default=(), repr=False)

    @model_validator(mode="after")
    def require_spellings_only_when_searchable(self) -> Self:
        if bool(self.spellings) != (self.state == "searchable"):
            raise ValueError("a searchable skill, and no other, has spellings")
        return self


class SkillMentions(BaseModel):
    """Positions in `postings` and `open_counts` follow the order of the skills searched for."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    postings: dict[UUID, frozenset[int]] = Field(repr=False)
    open_counts: tuple[int | None, ...] = Field(repr=False)
