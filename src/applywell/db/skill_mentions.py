from collections import Counter
from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Integer,
    Row,
    and_,
    case,
    func,
    literal,
    null,
    select,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY, TSVECTOR, array
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.models import JobBoardRecord, JobPostingRecord
from applywell.db.skill_proof import named_by
from applywell.schemas.skills import SkillMentions, SkillSearch


async def read_skill_mentions(
    session: AsyncSession,
    skills: Sequence[SkillSearch],
    among: Sequence[ColumnElement[bool]] = (),
) -> SkillMentions:
    """Which skills each open posting that meets `among` names, and how many open postings name
    each skill. The conditions may use the columns of a posting and of its board."""
    named: Counter[int] = Counter()
    postings: dict[UUID, frozenset[int]] = {}
    searched = {place: skill for place, skill in enumerate(skills) if skill.state == "searchable"}
    if searched:
        for job_id, places, wanted in await _read_named(session, searched, among):
            named.update(places)
            if wanted:
                postings[job_id] = frozenset(places)
    return SkillMentions(
        postings=postings,
        open_counts=tuple(
            named[place] if place in searched else None for place in range(len(skills))
        ),
    )


async def _read_named(
    session: AsyncSession,
    searched: dict[int, SkillSearch],
    among: Sequence[ColumnElement[bool]],
) -> Sequence[Row[UUID, list[int], bool]]:
    # One reading of the postings for every skill: a proof matches too widely for the index, and
    # deleting no word unpacks a posting's words once rather than once for each skill.
    read = (
        select(
            JobPostingRecord.id,
            func.ts_delete(JobPostingRecord.search_vector, "", type_=TSVECTOR).label("words"),
        )
        .where(JobPostingRecord.closed_at.is_(None))
        .offset(0)
        .subquery("read")
    )
    places = array(
        [
            case((read.c.words.bool_op("@@")(named_by(skill)), literal(place, Integer)))
            for place, skill in searched.items()
        ]
    )
    naming = (
        select(read.c.id, func.array_remove(places, null(), type_=ARRAY(Integer)).label("skills"))
        # Without this the filter below would search every posting a second time.
        .offset(0)
        .subquery("naming")
    )
    result = await session.execute(
        select(naming.c.id, naming.c.skills, and_(true(), *among))
        .select_from(naming)
        .join(JobPostingRecord, JobPostingRecord.id == naming.c.id)
        .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
        .where(func.cardinality(naming.c.skills) > 0)
    )
    return result.all()
