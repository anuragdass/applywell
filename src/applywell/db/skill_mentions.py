from collections import Counter
from collections.abc import Mapping, Sequence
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
    or_,
    select,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY, TSVECTOR, array
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.models import JobBoardRecord, JobPostingRecord
from applywell.db.search_words import read_search_words
from applywell.db.skill_proof import named_by
from applywell.schemas.open_jobs import WordSet
from applywell.schemas.skills import SkillMentions, SkillSearch

_COMPANY = func.coalesce(JobBoardRecord.company_key, JobPostingRecord.company_key, "")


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
    employers = await _read_employers(session)
    # One reading of the postings for every skill: a proof matches too widely for the index, and
    # deleting no word unpacks a posting's words once rather than once for each skill.
    read = (
        select(
            JobPostingRecord.id,
            func.ts_delete(JobPostingRecord.search_vector, "", type_=TSVECTOR).label("words"),
            _COMPANY.label("company"),
        )
        .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
        .where(JobPostingRecord.closed_at.is_(None))
        .offset(0)
        .subquery("read")
    )
    places = array(
        [
            case((_names(skill, read.c.words, read.c.company, employers), literal(place, Integer)))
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


async def _read_employers(session: AsyncSession) -> Mapping[WordSet, tuple[str, ...]]:
    """The companies of the open postings, under the words a posting would name them by."""
    keys = (
        await session.scalars(
            select(_COMPANY)
            .select_from(JobPostingRecord)
            .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
            .where(JobPostingRecord.closed_at.is_(None))
            .distinct()
        )
    ).all()
    employers: dict[WordSet, tuple[str, ...]] = {}
    for key, words in zip(keys, await read_search_words(session, keys), strict=True):
        employers[words] = (*employers.get(words, ()), key)
    return employers


def _names(
    skill: SkillSearch,
    words: ColumnElement[str],
    company: ColumnElement[str],
    employers: Mapping[WordSet, tuple[str, ...]],
) -> ColumnElement[bool]:
    """A posting does not name a skill by writing its own employer's name, unless the wording
    around it proves the skill."""
    own = tuple(spelling for spelling in skill.spellings if spelling in employers)
    others = tuple(spelling for spelling in skill.spellings if spelling not in employers)
    ways: list[ColumnElement[bool]] = []
    if others or skill.proof:
        ways.append(words.bool_op("@@")(named_by(others, skill.proof)))
    if own:
        keys = [key for spelling in own for key in employers[spelling]]
        ways.append(and_(words.bool_op("@@")(named_by(own, None)), company.not_in(keys)))
        if skill.at_employer:
            proven = words.bool_op("@@")(named_by((), skill.at_employer))
            # Asked of the employer's own postings only, which saves reading the rest twice.
            ways.append(and_(company.in_(keys), proven))
    return or_(*ways)
