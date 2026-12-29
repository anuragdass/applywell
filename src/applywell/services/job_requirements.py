"""What the AI read in a posting, set against the confirmed facts of a person."""

from collections.abc import Sequence
from datetime import date
from textwrap import shorten
from typing import Final, assert_never
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.posting_readings import read_requirements
from applywell.schemas.career import (
    Achievement,
    Certification,
    Education,
    Job,
    Language,
    Link,
    Skill,
)
from applywell.schemas.job_fit import ComparedRequirement, ReadRequirements
from applywell.schemas.profile import (
    ConfirmedFact,
    FactValue,
    FullName,
    JobPreferences,
    Markets,
    Phone,
    Residence,
    WorkEligibility,
)
from applywell.schemas.requirements import PostingRequirements
from applywell.services.requirement_fit import compare_requirements

# An achievement can be a whole sentence, and it is named within one.
NEAR_NAME_MAX_LENGTH: Final = 80


async def read_compared_requirements(
    session: AsyncSession,
    posting_ids: Sequence[UUID],
    confirmed: Sequence[ConfirmedFact],
    today: date,
) -> dict[UUID, ReadRequirements]:
    """Only for the postings that have been read."""
    readings = await read_requirements(session, posting_ids)
    asked = [
        reading.model_copy(
            update={
                "requirements": tuple(one for one in reading.requirements if one.strength != "used")
            }
        )
        for reading in readings.values()
    ]
    answers = await compare_with_profile(session, asked, confirmed, today)
    return {
        posting_id: ReadRequirements(
            compared=compared,
            partly_read=reading.partly_read or any(one.evidence for one in reading.dropped),
        )
        for (posting_id, reading), compared in zip(readings.items(), answers, strict=True)
    }


async def compare_with_profile(
    session: AsyncSession,
    readings: Sequence[PostingRequirements],
    confirmed: Sequence[ConfirmedFact],
    today: date,
) -> tuple[tuple[ComparedRequirement, ...], ...]:
    """The requirements of each reading in their order."""
    names = {fact.id: _name_of(fact.value) for fact in confirmed}
    answers = await compare_requirements(session, readings, confirmed, today)
    return tuple(
        tuple(
            ComparedRequirement(
                answered=one,
                near=tuple(name for fact_id in one.fact_ids if (name := names[fact_id])),
            )
            for one in answered
        )
        for answered in answers
    )


def _name_of(value: FactValue) -> str | None:
    match value:
        case Skill() | Certification() | Language():
            return value.name
        case Achievement():
            return shorten(value.name, NEAR_NAME_MAX_LENGTH, placeholder="…")
        case Job():
            return value.title or value.employer
        case Education():
            return value.degree_held or value.field or value.institution
        case (
            FullName()
            | Phone()
            | Residence()
            | Markets()
            | Link()
            | WorkEligibility()
            | JobPreferences()
        ):
            return None
        case _:
            assert_never(value)
