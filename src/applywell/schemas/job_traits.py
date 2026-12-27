"""What a posting plainly states about the kind of job, and what a person accepts of it."""

from pydantic import BaseModel, ConfigDict, Field

from applywell.schemas.jobs import Workplace
from applywell.schemas.profile import Level


class TraitModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class JobTraits(TraitModel):
    levels: tuple[Level, ...] = ()
    """Empty where the title states none."""
    workplaces: tuple[Workplace, ...] = ()
    """Empty where the posting does not state it for every place."""
    cities: tuple[str, ...] | None = None
    """The areas its places lie in; None where a place names no known city."""


class AcceptedTraits(TraitModel):
    """An empty choice accepts every job."""

    levels: tuple[Level, ...] = Field(default=(), repr=False)
    workplaces: tuple[Workplace, ...] = Field(default=(), repr=False)
    cities: tuple[str, ...] = Field(default=(), repr=False)


class LevelMismatch(TraitModel):
    stated: tuple[Level, ...] = Field(min_length=1)
    accepted: tuple[Level, ...] = Field(min_length=1, repr=False)


class WorkplaceMismatch(TraitModel):
    stated: tuple[Workplace, ...] = Field(min_length=1)
    accepted: tuple[Workplace, ...] = Field(min_length=1, repr=False)


class PreferenceMismatch(TraitModel):
    """Where a posting plainly states something else than the person accepts."""

    level: LevelMismatch | None = None
    workplace: WorkplaceMismatch | None = None
    in_another_city: bool = False


class LevelWords(TraitModel):
    name: Level
    words: tuple[str, ...] = Field(min_length=1)
    only_before: tuple[str, ...] = ()
    only_after: tuple[str, ...] = ()
    not_before: tuple[str, ...] = ()
    not_after: tuple[str, ...] = ()
    says_nothing_alone: bool = False


class JobLevels(TraitModel):
    level_of_another: tuple[str, ...]
    level: tuple[LevelWords, ...] = Field(min_length=1)


class CityAreas(TraitModel):
    areas: dict[str, tuple[str, ...]]
