"""Requirements as the AI would have read them in a posting."""

from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from applywell.db.connection import Database
from applywell.db.models import JobPostingRecord, PostingReadingRecord
from applywell.schemas.requirements import (
    Alternative,
    PostingRequirements,
    Requirement,
    RequirementKind,
    Strength,
)


@dataclass(frozen=True)
class Asks:
    """One requirement; a name of None is experience in general."""

    kind: RequirementKind
    names: tuple[str | None, ...]
    years: float | None = None
    others: bool = False
    strength: Strength = "must"
    says: str = field(default="As the posting says it.")

    def requirement(self) -> Requirement:
        return Requirement(
            kind=self.kind,
            strength=self.strength,
            any_of=tuple(Alternative(name=name, years=self.years) for name in self.names),
            others_accepted=self.others,
            evidence=self.says,
        )


def asking(*asked: Asks, partly_read: bool = False) -> PostingRequirements:
    return PostingRequirements(
        requirements=tuple(one.requirement() for one in asked),
        dropped=(),
        instructions_found=False,
        partly_read=partly_read,
    )


async def was_read(database: Database, posting_id: UUID, *asked: Asks) -> str:
    """Returns the key of the text."""
    async with database.unit_of_work() as session:
        text_key = (
            await session.execute(
                select(JobPostingRecord.text_key).where(JobPostingRecord.id == posting_id)
            )
        ).scalar_one()
        await session.execute(
            insert(PostingReadingRecord).values(
                text_key=text_key,
                started_at=func.now(),
                read_at=func.now(),
                requirements=asking(*asked).model_dump(mode="json"),
            )
        )
    return text_key
