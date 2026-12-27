"""Skills as they are searched for in job postings. A skill name is personal data."""

from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from applywell.schemas.open_jobs import SpellingGroup, WordSet

# unproven: no posting can prove the skill. unreadable: nothing to search.
type SkillState = Literal["searchable", "unproven", "unreadable"]


class Wording[Phrase](BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    beside: tuple[Phrase, ...] = Field(min_length=1)
    joined: tuple[Phrase, ...] = Field(min_length=1)
    before: tuple[Phrase, ...] = Field(min_length=1)
    after: tuple[Phrase, ...] = Field(min_length=1)
    not_after: tuple[Phrase, ...] = Field(min_length=1)
    after_listed: tuple[Phrase, ...] = Field(min_length=1)
    end: tuple[Phrase, ...] = Field(min_length=1)


class ListedWord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    word: str
    company: tuple[str, ...] = ()
    unless: tuple[str, ...] = ()
    not_right_after: tuple[str, ...] = ()
    not_right_before: tuple[str, ...] = ()


class SkillSpellings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    group: tuple[SpellingGroup, ...] = Field(min_length=1)
    known: tuple[str, ...] = Field(min_length=1)
    unprovable: tuple[str, ...]
    wording: Wording[str]
    listed: tuple[ListedWord, ...]


class WordProof(BaseModel):
    """A single word, and what besides the wording makes a posting prove it."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    word: str = Field(min_length=1, repr=False)
    listed: bool = False
    company: tuple[WordSet, ...] = Field(default=(), repr=False)
    unless: tuple[WordSet, ...] = Field(default=(), repr=False)
    not_right_after: tuple[str, ...] = Field(default=(), repr=False)
    not_right_before: tuple[str, ...] = Field(default=(), repr=False)


class Proof(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    wording: Wording[WordSet] = Field(repr=False)
    words: tuple[WordProof, ...] = Field(min_length=1, repr=False)


class SkillSearch(BaseModel):
    """A posting names the skill when it holds one of the `spellings`, or proves a word."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    names: tuple[str, ...] = Field(min_length=1, repr=False)
    state: SkillState
    spellings: tuple[WordSet, ...] = Field(default=(), repr=False)
    proof: Proof | None = None

    @model_validator(mode="after")
    def require_something_to_search_for_only_when_searchable(self) -> Self:
        if bool(self.spellings or self.proof) != (self.state == "searchable"):
            raise ValueError("a searchable skill, and no other, has spellings or a proof")
        return self


class SkillMentions(BaseModel):
    """Positions in `postings` and `open_counts` follow the order of the skills searched for."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    postings: dict[UUID, frozenset[int]] = Field(repr=False)
    open_counts: tuple[int | None, ...] = Field(repr=False)
