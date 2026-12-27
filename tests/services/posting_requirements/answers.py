"""What a model might answer for an invented posting, pointing at the lines that hold the names."""

from langchain_core.messages import AIMessage

from applywell.config import Settings
from applywell.schemas.requirements import (
    PostingRequirements,
    Requirement,
    RequirementKind,
    Strength,
)
from applywell.services.posting_requirements import extract_posting_requirements
from applywell.services.posting_requirements.reading import posting_text
from tests.services.resume_facts.fake_model import UseModel, reply


def line_of(title: str, description: str, name: str) -> int:
    lines = posting_text(title, description).split("\n")
    return next(number for number, line in enumerate(lines, 1) if name in line)


def item(
    title: str,
    description: str,
    *names: str,
    kind: RequirementKind = "skill",
    years: float | None = None,
    strength: Strength = "must",
) -> dict[str, object]:
    lines = [line_of(title, description, name) for name in names]
    any_of = [{"name": name, "years": years} for name in names]
    return {"lines": lines, "kind": kind, "any_of": any_of, "strength": strength}


def answering(*items: object) -> AIMessage:
    return reply({"requirements": list(items)}, "PostingAnswer")


type Years = float | tuple[float | None, ...] | None
type Found = tuple[str, tuple[str, ...], bool, Years]


def claim(
    line: int,
    *names: str,
    kind: str = "skill",
    years: float | None = None,
    strength: str = "must",
) -> dict[str, object]:
    """`years` are claimed for each name; without a name, they are a length of nothing named."""
    any_of = [{"name": name, "years": years} for name in names or ("",)]
    return {"lines": [line], "kind": kind, "any_of": any_of, "strength": strength}


def names_of(requirement: Requirement) -> tuple[str, ...]:
    return tuple(one.name for one in requirement.any_of if one.name)


def years_of(requirement: Requirement) -> Years:
    """The one length that every alternative asks, or else each one's own."""
    each = tuple(one.years for one in requirement.any_of)
    return each[0] if len(set(each)) == 1 else each


def found(result: PostingRequirements) -> list[Found]:
    return [
        (one.strength, names_of(one), one.others_accepted, years_of(one))
        for one in result.requirements
    ]


async def read(
    use_model: UseModel, settings: Settings, description: str, *claims: object
) -> PostingRequirements:
    use_model(answering(*claims))
    return await extract_posting_requirements("Supervisor", description, settings)
