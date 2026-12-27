"""What a model reads in a posting. Code proves the words and may only weaken what is claimed."""

from typing import Annotated, get_args

from pydantic import BeforeValidator, Field

from applywell.schemas.copied_answer import (
    Answer,
    LineNumbers,
    Text,
    as_list,
    as_object,
    at_most,
)
from applywell.schemas.requirements import RequirementKind, Strength

_KINDS = frozenset(get_args(RequirementKind.__value__))
_STRENGTHS = frozenset(get_args(Strength.__value__))


def _as_kind(value: object) -> object:
    return value if isinstance(value, str) and value in _KINDS else "other"


def _as_strength(value: object) -> object:
    return value if isinstance(value, str) and value in _STRENGTHS else "unclear"


def _as_flag(value: object) -> bool:
    return value is True or value == "true"


def _as_years(value: object) -> float | None:
    try:
        years = float(value) if isinstance(value, int | float | str) else 0.0
    except ValueError:
        return None
    return years if years > 0 else None


class AskedName(Answer):
    """One name that satisfies an item."""

    name: Text = Field(
        default="",
        description="Word for word from the lines. Empty only for a length in nothing named",
    )
    years: Annotated[float | None, BeforeValidator(_as_years)] = Field(
        default=None,
        description="Years asked of this name, else null",
    )


def _as_name(value: object) -> object:
    return {"name": value} if isinstance(value, str) else as_object(value)


class AskedItem(Answer):
    """One thing the posting asks for, or several that replace each other."""

    lines: LineNumbers = Field(default_factory=list, description="Lines that hold the names")
    kind: Annotated[RequirementKind, BeforeValidator(_as_kind)] = Field(
        default="other",
        description="skill: a tool, method or ability. experience: time or background in work. "
        "education. certificate: or licence. language: spoken. eligibility: right to work or "
        "place. other",
    )
    any_of: Annotated[
        list[Annotated[AskedName, BeforeValidator(_as_name)]],
        BeforeValidator(as_list),
        at_most(30),
    ] = Field(default_factory=list, description="Several only if any one of them will do")
    strength: Annotated[Strength, BeforeValidator(_as_strength)] = Field(
        default="unclear",
        description="must: required. nice: preferred or a plus. used: only the duties speak of "
        "it. unclear: the words do not say",
    )
    others: Annotated[bool, BeforeValidator(_as_flag)] = Field(
        default=False, description="True if it also accepts things that are not named"
    )


class PostingAnswer(Answer):
    """What one job posting asks of an applicant."""

    requirements: Annotated[
        list[Annotated[AskedItem, BeforeValidator(as_object)]], at_most(100)
    ] = Field(description="One item for each thing asked, in posting order")
