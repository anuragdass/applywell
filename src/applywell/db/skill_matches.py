from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Integer,
    Select,
    Uuid,
    and_,
    column,
    delete,
    exists,
    func,
    literal,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, Insert, insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.accounts import lock_account
from applywell.db.clock import from_now
from applywell.db.events import publish_event
from applywell.db.models import (
    AccountRecord,
    JobPostingRecord,
    SkillMatchRecord,
    SkillMatchSkillRecord,
    SkillMatchStateRecord,
)
from applywell.schemas.events import JobsChanged
from applywell.schemas.skills import AccountSkills, CountedSkill, SkillMatches, SkillMatchingClaim

_STATE = SkillMatchStateRecord


class SupersededMatchingError(Exception):
    """Raised inside the unit of work, which takes back what a late run had written."""

    def __init__(self) -> None:
        super().__init__("a newer claim has taken over this matching")


async def mark_skills_changed(session: AsyncSession, account_id: UUID) -> None:
    due = insert(_STATE).values(account_id=account_id, next_matching_at=from_now(0))
    await session.execute(_bring_forward(due))


async def mark_postings_changed(session: AsyncSession, gather_seconds: float) -> None:
    """Every account, so that one whose first skill is being added cannot be passed over."""
    due = _insert_states(_accounts(from_now(gather_seconds)))
    await session.execute(_bring_forward(due))


async def add_missing_skill_match_states(session: AsyncSession) -> None:
    missing = ~exists().where(_STATE.account_id == AccountRecord.id)
    await session.execute(
        _insert_states(_accounts(from_now(0)).where(missing)).on_conflict_do_nothing()
    )


async def due_skill_matching_ids(session: AsyncSession, limit: int) -> Sequence[UUID]:
    due = await session.scalars(
        select(_STATE.account_id)
        .where(_is_due())
        .order_by(func.coalesce(_STATE.leased_until, _STATE.next_matching_at), _STATE.account_id)
        .limit(limit)
    )
    return due.all()


async def claim_skill_matching(
    session: AsyncSession, account_id: UUID, lease_seconds: float
) -> SkillMatchingClaim | None:
    if not await lock_account(session, account_id):
        return None
    result = await session.execute(
        update(_STATE)
        .where(_STATE.account_id == account_id, _is_due())
        .values(
            next_matching_at=None,
            leased_until=from_now(lease_seconds),
            unfinished_claims=_STATE.unfinished_claims + 1,
        )
        .returning(_STATE.leased_until, _STATE.unfinished_claims)
    )
    row = result.one_or_none()
    if row is None:
        return None
    leased_until, attempt = row
    return SkillMatchingClaim(account_id=account_id, leased_until=leased_until, attempt=attempt)


async def save_skill_matches(
    session: AsyncSession, claim: SkillMatchingClaim, matches: SkillMatches
) -> None:
    """Writes only what differs from what is stored."""
    if not await lock_account(session, claim.account_id):
        return
    await _save_skills(session, claim.account_id, matches.skills)
    await _save_postings(session, claim.account_id, matches.postings)
    # Last: a change that marks the account then waits for the commit only, not for the writes.
    await _end_claim(
        session, claim, matched_at=func.now(), failed_at=None, left_out=matches.left_out
    )
    await publish_event(session, claim.account_id, JobsChanged())


async def record_skill_matching_failure(session: AsyncSession, claim: SkillMatchingClaim) -> None:
    if await lock_account(session, claim.account_id):
        await _end_claim(session, claim, failed_at=func.now())
        await publish_event(session, claim.account_id, JobsChanged())


async def read_account_skills(session: AsyncSession, account_id: UUID) -> AccountSkills:
    result = await session.execute(
        select(_STATE, SkillMatchSkillRecord)
        .outerjoin(SkillMatchSkillRecord, SkillMatchSkillRecord.account_id == _STATE.account_id)
        .where(_STATE.account_id == account_id)
        .order_by(SkillMatchSkillRecord.position)
    )
    rows = result.all()
    if not rows:
        return AccountSkills()
    state = rows[0][0]
    return AccountSkills(
        skills=tuple(CountedSkill.model_validate(skill) for _, skill in rows if skill),
        left_out=state.left_out,
        matched_at=state.matched_at,
        failed_at=state.failed_at,
        scheduled=state.next_matching_at is not None or state.leased_until is not None,
    )


def _is_due() -> ColumnElement[bool]:
    now = func.clock_timestamp()
    # A claim clears the due time, so an expired lease stands for the run that did not finish.
    return or_(
        and_(_STATE.leased_until.is_(None), _STATE.next_matching_at <= now),
        _STATE.leased_until <= now,
    )


def _accounts(due: ColumnElement[datetime]) -> Select[UUID, datetime]:
    # One order for all who mark many rows, and no account that is being deleted.
    return (
        select(AccountRecord.id, due)
        .order_by(AccountRecord.id)
        .with_for_update(read=True, key_share=True, of=AccountRecord)
    )


def _insert_states(accounts: Select[UUID, datetime]) -> Insert:
    return insert(_STATE).from_select([_STATE.account_id, _STATE.next_matching_at], accounts)


def _bring_forward(states: Insert) -> Insert:
    # LEAST passes over NULL: the earlier time stays, so no later change can put a run off.
    earlier = func.least(_STATE.next_matching_at, states.excluded.next_matching_at)
    return states.on_conflict_do_update(
        index_elements=[_STATE.account_id], set_={_STATE.next_matching_at.key: earlier}
    )


async def _end_claim(session: AsyncSession, claim: SkillMatchingClaim, **outcome: object) -> None:
    ended = await session.scalar(
        update(_STATE)
        # The lease end identifies the claim: a newer claim has another one.
        .where(_STATE.account_id == claim.account_id, _STATE.leased_until == claim.leased_until)
        .values(
            leased_until=None,
            unfinished_claims=0,
            **outcome,
        )
        .returning(_STATE.account_id)
    )
    if ended is None:
        raise SupersededMatchingError


async def _save_skills(
    session: AsyncSession, account_id: UUID, skills: Sequence[CountedSkill]
) -> None:
    await session.execute(
        delete(SkillMatchSkillRecord).where(
            SkillMatchSkillRecord.account_id == account_id,
            SkillMatchSkillRecord.position >= len(skills),
        )
    )
    if not skills:
        return
    statement = insert(SkillMatchSkillRecord).values(
        [
            {
                "account_id": account_id,
                "position": position,
                "fact_ids": list(skill.fact_ids),
                "open_count": skill.open_count,
            }
            for position, skill in enumerate(skills)
        ]
    )
    offered = statement.excluded
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[SkillMatchSkillRecord.account_id, SkillMatchSkillRecord.position],
            set_={"fact_ids": offered.fact_ids, "open_count": offered.open_count},
            where=or_(
                SkillMatchSkillRecord.fact_ids != offered.fact_ids,
                SkillMatchSkillRecord.open_count.is_distinct_from(offered.open_count),
            ),
        )
    )


async def _save_postings(
    session: AsyncSession, account_id: UUID, postings: dict[UUID, frozenset[int]]
) -> None:
    # One parameter for any number of postings, compared with the stored rows inside Postgres.
    rows = [
        {"posting_id": str(posting_id), "positions": sorted(positions)}
        for posting_id, positions in postings.items()
    ]
    found = (
        func.jsonb_to_recordset(literal(rows, JSONB))
        .table_valued(column("posting_id", Uuid), column("positions", ARRAY(Integer)))
        .render_derived(name="found", with_types=True)
    )
    stored = SkillMatchRecord.account_id == account_id
    await session.execute(
        delete(SkillMatchRecord)
        .where(stored, ~exists().where(found.c.posting_id == SkillMatchRecord.posting_id))
        .execution_options(synchronize_session=False)
    )
    differing = select(literal(account_id, Uuid), found.c.posting_id, found.c.positions).where(
        # A posting deleted since the search is passed over.
        exists().where(JobPostingRecord.id == found.c.posting_id),
        ~exists().where(
            stored,
            SkillMatchRecord.posting_id == found.c.posting_id,
            SkillMatchRecord.positions == found.c.positions,
        ),
    )
    statement = insert(SkillMatchRecord).from_select(
        [SkillMatchRecord.account_id, SkillMatchRecord.posting_id, SkillMatchRecord.positions],
        differing,
    )
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[SkillMatchRecord.account_id, SkillMatchRecord.posting_id],
            set_={"positions": statement.excluded.positions},
        )
    )
