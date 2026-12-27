"""Which of the postings the AI has read are ruled out for an account by its confirmed facts."""

from collections.abc import Mapping, Sequence
from datetime import date
from uuid import UUID

from sqlalchemy import (
    CTE,
    Boolean,
    ColumnElement,
    Text,
    cast,
    column,
    exists,
    func,
    literal,
    select,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY, aggregate_order_by, insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.accounts import lock_account
from applywell.db.models import (
    JobPostingRecord,
    PostingReadingRecord,
    PostingVerdictRecord,
    ProfileFactRecord,
)
from applywell.schemas.requirement_fit import PostingsToCompare
from applywell.schemas.requirements import PostingRequirements

_VERDICT = PostingVerdictRecord
_READING = PostingReadingRecord


async def accounts_to_compare(session: AsyncSession, today: date, limit: int) -> Sequence[UUID]:
    """Drawn by lot, so that no account can keep the others waiting."""
    profile = _profiles(today)
    outdated = exists().where(*_to_compare(profile))
    drawn = await session.scalars(
        select(profile.c.account_id).where(outdated).order_by(func.random()).limit(limit)
    )
    return drawn.all()


async def read_postings_to_compare(
    session: AsyncSession, account_id: UUID, today: date, limit: int
) -> PostingsToCompare | None:
    """None when every verdict of the account is up to date."""
    profile = _profiles(today)
    result = await session.execute(
        select(profile.c.profile_key, _READING.text_key, _READING.requirements)
        .select_from(profile)
        .join(_READING, true())
        .where(profile.c.account_id == account_id, *_to_compare(profile))
        .order_by(_READING.read_at.desc(), _READING.text_key)
        .limit(limit)
    )
    rows = result.all()
    if not rows:
        return None
    return PostingsToCompare(
        profile_key=rows[0].profile_key,
        readings={
            row.text_key: PostingRequirements.model_validate(row.requirements) for row in rows
        },
    )


async def save_verdicts(
    session: AsyncSession, account_id: UUID, profile_key: str, ruled_out: Mapping[str, bool]
) -> None:
    """A run that worked from older facts leaves their key, by which the next one finds it."""
    if not await lock_account(session, account_id):
        return
    found = (
        func.unnest(
            literal(list(ruled_out), ARRAY(Text)), literal(list(ruled_out.values()), ARRAY(Boolean))
        )
        .table_valued(column("text_key", Text), column("ruled_out", Boolean))
        .render_derived(name="found")
    )
    statement = insert(_VERDICT).from_select(
        [_VERDICT.account_id, _VERDICT.text_key, _VERDICT.ruled_out, _VERDICT.profile_key],
        # One order for all who write many rows.
        select(
            literal(account_id), found.c.text_key, found.c.ruled_out, literal(profile_key)
        ).order_by(found.c.text_key),
    )
    offered = statement.excluded
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[_VERDICT.account_id, _VERDICT.text_key],
            set_={"ruled_out": offered.ruled_out, "profile_key": offered.profile_key},
        )
    )


def _profiles(today: date) -> CTE:
    """What a verdict rests on: the confirmed facts, and the day up to which a job has lasted."""
    values = func.string_agg(
        cast(ProfileFactRecord.value, Text), aggregate_order_by(literal("\n"), ProfileFactRecord.id)
    )
    return (
        select(
            ProfileFactRecord.account_id,
            func.md5(literal(today.isoformat()) + values).label("profile_key"),
        )
        .where(ProfileFactRecord.confirmed_at.is_not(None))
        .group_by(ProfileFactRecord.account_id)
        .cte("profile")
    )


def _to_compare(profile: CTE) -> tuple[ColumnElement[bool], ...]:
    return (
        _READING.read_at.is_not(None),
        exists().where(
            JobPostingRecord.text_key == _READING.text_key, JobPostingRecord.closed_at.is_(None)
        ),
        ~exists().where(
            _VERDICT.account_id == profile.c.account_id,
            _VERDICT.text_key == _READING.text_key,
            _VERDICT.profile_key == profile.c.profile_key,
        ),
    )
