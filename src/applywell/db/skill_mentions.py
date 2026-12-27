from collections import Counter
from collections.abc import Sequence
from functools import reduce
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Integer,
    Row,
    and_,
    func,
    literal,
    literal_column,
    select,
    true,
    union_all,
)
from sqlalchemy.dialects.postgresql import ARRAY, TSQUERY
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.models import JobBoardRecord, JobPostingRecord
from applywell.schemas.open_jobs import WordSet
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
    searched = {place: skill.spellings for place, skill in enumerate(skills) if skill.spellings}
    if searched:
        for job_id, places, wanted in await _read_named(session, searched, among):
            named.update(places)
            if wanted:
                postings[job_id] = frozenset(places)
    return SkillMentions(
        postings=postings,
        open_counts=tuple(
            named[place] if skill.spellings else None for place, skill in enumerate(skills)
        ),
    )


async def _read_named(
    session: AsyncSession,
    searched: dict[int, tuple[WordSet, ...]],
    among: Sequence[ColumnElement[bool]],
) -> Sequence[Row[UUID, list[int], bool]]:
    # One branch for each skill: the index serves each, and Postgres can share them among workers.
    naming = union_all(
        *(
            select(literal(place, Integer).label("skill"), JobPostingRecord.id).where(
                JobPostingRecord.search_vector.bool_op("@@")(_any_of(spellings)),
                JobPostingRecord.closed_at.is_(None),
            )
            for place, spellings in searched.items()
        )
    ).subquery("naming")
    found = (
        select(naming.c.id, func.array_agg(naming.c.skill, type_=ARRAY(Integer)).label("skills"))
        .group_by(naming.c.id)
        .subquery("found")
    )
    result = await session.execute(
        select(found.c.id, found.c.skills, and_(true(), *among))
        .select_from(found)
        .join(JobPostingRecord, JobPostingRecord.id == found.c.id)
        .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
    )
    return result.all()


def _any_of(spellings: Sequence[WordSet]) -> ColumnElement[str]:
    phrases: list[ColumnElement[str]] = [
        func.phraseto_tsquery(literal_column("'simple'::regconfig"), " ".join(words), type_=TSQUERY)
        for words in spellings
    ]
    return reduce(lambda either, phrase: either.op("||")(phrase), phrases)
