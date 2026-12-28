from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime
from itertools import batched
from types import MappingProxyType
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Float,
    RowMapping,
    String,
    Uuid,
    all_,
    and_,
    any_,
    case,
    column,
    exists,
    func,
    literal,
    or_,
    select,
    update,
    values,
)
from sqlalchemy.dialects.postgresql import ARRAY, distinct_on, insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.clock import from_now
from applywell.db.models import AddedCompanyRecord, JobBoardRecord, JobPostingRecord
from applywell.schemas.job_boards import (
    BoardClaim,
    BoardRead,
    JobBoard,
    ReadListing,
    ReadPosting,
    RefreshSummary,
)
from applywell.schemas.job_places import JobPlaces
from applywell.schemas.jobs import FeedFailure, JobPosting, RejectedPosting
from applywell.schemas.same_job import GroupFounder, StoredPosting
from applywell.schemas.starter_companies import StarterCompany

_BATCH_SIZE = 500
_CONTENT = (
    JobPostingRecord.company,
    JobPostingRecord.title,
    JobPostingRecord.locations,
    JobPostingRecord.workplace,
    JobPostingRecord.description,
    JobPostingRecord.url,
    JobPostingRecord.source_published_at,
    JobPostingRecord.source_updated_at,
)
_TRAITS = (
    JobPostingRecord.stated_levels,
    JobPostingRecord.stated_workplaces,
    JobPostingRecord.stated_cities,
)


class JobBoardNotFoundError(Exception):
    pass


async def store_starter_boards(session: AsyncSession, companies: Sequence[StarterCompany]) -> int:
    identity = (JobBoardRecord.platform, JobBoardRecord.region, JobBoardRecord.name)
    listed = values(
        *(column(part.key, String) for part in identity),
        column(JobBoardRecord.company.key, String),
        name="listed",
    ).data(
        [(it.address.platform, it.address.region, it.address.name, it.company) for it in companies]
    )
    # Conflicting rows lock even if unchanged; one order for all callers keeps them from deadlock.
    incomplete = (
        select(listed)
        .where(
            ~exists().where(
                JobBoardRecord.platform == listed.c.platform,
                JobBoardRecord.region.is_not_distinct_from(listed.c.region),
                JobBoardRecord.name == listed.c.name,
                JobBoardRecord.company.is_not(None),
                JobBoardRecord.watched,
            )
        )
        .order_by(listed.c.platform, listed.c.region, listed.c.name)
    )
    upsert = insert(JobBoardRecord).from_select([it.key for it in listed.c], incomplete)
    written = await session.scalars(
        upsert.on_conflict_do_update(
            index_elements=identity,
            set_={
                JobBoardRecord.company.key: func.coalesce(
                    JobBoardRecord.company, upsert.excluded.company
                ),
                JobBoardRecord.watched.key: True,
            },
            where=or_(JobBoardRecord.company.is_(None), ~JobBoardRecord.watched),
        ).returning(JobBoardRecord.id)
    )
    return len(written.all())


async def due_board_ids(session: AsyncSession, limit: int) -> Sequence[UUID]:
    someone_waits = and_(
        JobBoardRecord.last_checked_at.is_(None),
        exists().where(AddedCompanyRecord.board_id == JobBoardRecord.id),
    )
    due = await session.scalars(
        select(JobBoardRecord.id)
        .where(JobBoardRecord.watched, JobBoardRecord.next_refresh_at <= func.now())
        # Someone waits for a company they have just added.
        .order_by(someone_waits.desc(), JobBoardRecord.next_refresh_at, JobBoardRecord.id)
        .limit(limit)
    )
    return due.all()


async def claim_board_refresh(
    session: AsyncSession, board_id: UUID, lease_seconds: float
) -> BoardClaim | None:
    result = await session.execute(
        update(JobBoardRecord)
        .where(
            JobBoardRecord.id == board_id,
            JobBoardRecord.watched,
            JobBoardRecord.next_refresh_at <= func.clock_timestamp(),
        )
        .values(
            next_refresh_at=from_now(lease_seconds),
            unfinished_claims=JobBoardRecord.unfinished_claims + 1,
        )
        .returning(JobBoardRecord.next_refresh_at, JobBoardRecord.unfinished_claims)
    )
    row = result.one_or_none()
    if row is None:
        return None
    leased_until, attempt = row
    return BoardClaim(board_id=board_id, leased_until=leased_until, attempt=attempt)


async def schedule_board_refresh(
    session: AsyncSession, claim: BoardClaim, delay_seconds: float
) -> bool:
    # The lease end identifies the claim: a newer claim or schedule has replaced it.
    scheduled = await session.scalar(
        update(JobBoardRecord)
        .where(
            JobBoardRecord.id == claim.board_id,
            JobBoardRecord.next_refresh_at == claim.leased_until,
        )
        .values(next_refresh_at=from_now(delay_seconds), unfinished_claims=0)
        .returning(JobBoardRecord.id)
    )
    return scheduled is not None


async def start_board_read(session: AsyncSession, board_id: UUID) -> BoardRead:
    result = await session.execute(
        select(JobBoardRecord, func.clock_timestamp()).where(JobBoardRecord.id == board_id)
    )
    row = result.one_or_none()
    if row is None:
        raise JobBoardNotFoundError("there is no such job board")
    record, started_at = row
    return BoardRead(board=JobBoard.model_validate(record), started_at=started_at)


async def record_read_failure(session: AsyncSession, read: BoardRead, failure: FeedFailure) -> None:
    await session.execute(
        update(JobBoardRecord)
        .where(
            JobBoardRecord.id == read.board.id,
            or_(
                JobBoardRecord.last_checked_at.is_(None),
                JobBoardRecord.last_checked_at < read.started_at,
            ),
        )
        .values(last_checked_at=read.started_at, last_failure=failure)
    )


async def lock_job_board(session: AsyncSession, board_id: UUID) -> JobBoardRecord:
    # The lock makes saves of one board take turns, so what one reads here stays true until commit.
    board = await session.scalar(
        select(JobBoardRecord).where(JobBoardRecord.id == board_id).with_for_update(key_share=True)
    )
    if board is None:
        raise JobBoardNotFoundError("there is no such job board")
    return board


async def read_open_postings(session: AsyncSession, board: JobBoard) -> dict[str, JobPosting]:
    """As their feed gave them, by the id they have there."""
    result = await session.execute(
        select(JobPostingRecord.external_id, *_CONTENT).where(
            JobPostingRecord.board_id == board.id, JobPostingRecord.closed_at.is_(None)
        )
    )
    return {
        row.external_id: JobPosting(
            platform=board.platform,
            board=board.name,
            external_id=row.external_id,
            company=row.company,
            title=row.title,
            locations=row.locations,
            workplace=row.workplace,
            description=row.description,
            url=row.url,
            published_at=row.source_published_at,
            updated_at=row.source_updated_at,
        )
        for row in result
    }


async def read_stored_postings(
    session: AsyncSession, board_id: UUID, external_ids: Sequence[str]
) -> tuple[StoredPosting, ...]:
    """The open postings of a board, and the closed ones among `external_ids`."""
    listed = literal(list(external_ids), ARRAY(String))
    result = await session.execute(
        select(
            JobPostingRecord.id,
            JobPostingRecord.external_id,
            JobPostingRecord.same_job_id,
            JobPostingRecord.title,
            JobPostingRecord.experience_minimum_years.label("minimum_years"),
            func.md5(JobPostingRecord.description).label("description_digest"),
        ).where(
            JobPostingRecord.board_id == board_id,
            or_(
                JobPostingRecord.closed_at.is_(None),
                JobPostingRecord.external_id == any_(listed),
            ),
        )
    )
    return tuple(StoredPosting.model_validate(row) for row in result)


async def read_group_founders(
    session: AsyncSession, board_id: UUID, same_job_ids: Sequence[UUID]
) -> tuple[GroupFounder, ...]:
    group = JobPostingRecord.same_job_id
    result = await session.execute(
        select(
            JobPostingRecord.id,
            JobPostingRecord.external_id,
            group,
            JobPostingRecord.title,
            JobPostingRecord.experience_minimum_years.label("minimum_years"),
            func.count().over(partition_by=group).label("size"),
        )
        .where(
            JobPostingRecord.board_id == board_id,
            group == any_(literal(list(same_job_ids), ARRAY(Uuid))),
        )
        .ext(distinct_on(group))
        .order_by(group, JobPostingRecord.id)
    )
    return tuple(GroupFounder.model_validate(row) for row in result)


async def read_descriptions(session: AsyncSession, posting_ids: Sequence[UUID]) -> dict[UUID, str]:
    wanted = literal(list(posting_ids), ARRAY(Uuid))
    result = await session.execute(
        select(JobPostingRecord.id, JobPostingRecord.description).where(
            JobPostingRecord.id == any_(wanted)
        )
    )
    return {row.id: row.description for row in result}


async def save_listing(
    session: AsyncSession,
    read: BoardRead,
    listing: ReadListing,
    same_jobs: Mapping[str, UUID] = MappingProxyType({}),
) -> RefreshSummary:
    """`same_jobs` holds, by external id, the ids that are to differ from the stored ones."""
    board = await lock_job_board(session, read.board.id)
    rejected = len(listing.rejected)
    stored_is_newer = (
        board.last_succeeded_at is not None and read.started_at <= board.last_succeeded_at
    )
    if stored_is_newer or not board.watched:
        return RefreshSummary(rejected=rejected, superseded=True)
    new = changed = reopened = 0
    for postings in batched(listing.postings, _BATCH_SIZE, strict=False):
        saved = await _save_postings(session, read, postings)
        new += saved.new
        changed += saved.changed
        reopened += saved.reopened
    await _store_same_jobs(session, read, same_jobs)
    closed = await _close_missing(session, read, listing.rejected)
    board.last_succeeded_at = read.started_at
    if board.last_checked_at is None or board.last_checked_at <= read.started_at:
        board.last_checked_at = read.started_at
        board.last_failure = None
    return RefreshSummary(
        new=new, changed=changed, closed=closed, reopened=reopened, rejected=rejected
    )


async def _save_postings(
    session: AsyncSession, read: BoardRead, postings: Sequence[ReadPosting]
) -> RefreshSummary:
    external_ids = literal([it.posting.external_id for it in postings], ARRAY(String))
    these = (
        JobPostingRecord.board_id == read.board.id,
        JobPostingRecord.external_id == any_(external_ids),
    )
    result = await session.execute(
        select(
            JobPostingRecord.id,
            JobPostingRecord.external_id,
            JobPostingRecord.closed_at,
            *_CONTENT,
            *_TRAITS,
        ).where(*these)
    )
    stored = {row.external_id: row._mapping for row in result}
    reopened = sum(row["closed_at"] is not None for row in stored.values())
    # Postgres computes the slow generated columns of every offered row: unchanged ones stay back.
    rows = [_row(read, it) for it in postings]
    differing = [
        row
        for row in rows
        if (old := stored.get(str(row["external_id"]))) is None
        or any(row[column.key] != old[column.key] for column in _CONTENT)
    ]
    new = len(postings) - len(stored)
    changed = len(differing) - new
    if differing:
        upsert = insert(JobPostingRecord)
        await session.execute(
            upsert.on_conflict_do_update(
                index_elements=[JobPostingRecord.board_id, JobPostingRecord.external_id],
                set_={column.key: upsert.excluded[column.key] for column in _CONTENT},
            ),
            differing,
            execution_options={"render_nulls": True},
        )
    await _correct_places(session, read, postings)
    await _correct_experience(session, read, postings)
    await _correct_traits(session, rows, stored)
    await session.execute(
        update(JobPostingRecord)
        .where(*these, JobPostingRecord.last_seen_at < read.started_at)
        .values(
            last_seen_at=read.started_at,
            closed_at=None,
            # Not started_at: a yes given during the read, before the closing, must not outlive it.
            reopened_at=case(
                (JobPostingRecord.closed_at.is_not(None), func.clock_timestamp()),
                else_=JobPostingRecord.reopened_at,
            ),
        )
        .execution_options(synchronize_session=False)
    )
    return RefreshSummary(new=new, changed=changed, reopened=reopened, rejected=0)


async def _correct_places(
    session: AsyncSession, read: BoardRead, postings: Sequence[ReadPosting]
) -> None:
    alike: defaultdict[JobPlaces, list[str]] = defaultdict(list)
    for it in postings:
        alike[it.places].append(it.posting.external_id)
    for places, external_ids in alike.items():
        markets = sorted(places.markets)
        await session.execute(
            update(JobPostingRecord)
            .where(
                JobPostingRecord.board_id == read.board.id,
                JobPostingRecord.external_id == any_(literal(external_ids, ARRAY(String))),
                or_(
                    JobPostingRecord.markets != literal(markets, JobPostingRecord.markets.type),
                    JobPostingRecord.has_unplaced_text != places.has_unplaced_text,
                ),
            )
            .values(markets=markets, has_unplaced_text=places.has_unplaced_text)
            .execution_options(synchronize_session=False)
        )


async def _correct_experience(
    session: AsyncSession, read: BoardRead, postings: Sequence[ReadPosting]
) -> None:
    read_now = (
        func.unnest(
            literal([it.posting.external_id for it in postings], ARRAY(String)),
            literal([it.experience.state for it in postings], ARRAY(String)),
            literal([it.experience.minimum_years for it in postings], ARRAY(Float)),
            literal([it.experience.evidence for it in postings], ARRAY(String)),
        )
        .table_valued(
            column("external_id", String),
            column("state", String),
            column("minimum_years", Float),
            column("evidence", String),
        )
        .render_derived(name="read_now")
    )
    await session.execute(
        update(JobPostingRecord)
        .where(
            JobPostingRecord.board_id == read.board.id,
            JobPostingRecord.external_id == read_now.c.external_id,
            or_(
                JobPostingRecord.experience_state != read_now.c.state,
                JobPostingRecord.experience_minimum_years.is_distinct_from(
                    read_now.c.minimum_years
                ),
                JobPostingRecord.experience_evidence.is_distinct_from(read_now.c.evidence),
            ),
        )
        .values(
            experience_state=read_now.c.state,
            experience_minimum_years=read_now.c.minimum_years,
            experience_evidence=read_now.c.evidence,
        )
        .execution_options(synchronize_session=False)
    )


async def _correct_traits(
    session: AsyncSession,
    rows: Sequence[Mapping[str, object]],
    stored: Mapping[str, RowMapping],
) -> None:
    corrected = [
        {"id": old["id"], **{column.key: row[column.key] for column in _TRAITS}}
        for row in rows
        if (old := stored.get(str(row["external_id"]))) is not None
        and any(row[column.key] != old[column.key] for column in _TRAITS)
    ]
    if corrected:
        await session.execute(update(JobPostingRecord), corrected)


async def _store_same_jobs(
    session: AsyncSession, read: BoardRead, same_jobs: Mapping[str, UUID]
) -> None:
    if not same_jobs:
        return
    found = (
        func.unnest(
            literal(list(same_jobs), ARRAY(String)),
            literal(list(same_jobs.values()), ARRAY(Uuid)),
        )
        .table_valued(column("external_id", String), column("same_job_id", Uuid))
        .render_derived(name="found")
    )
    await session.execute(
        update(JobPostingRecord)
        .where(
            JobPostingRecord.board_id == read.board.id,
            JobPostingRecord.external_id == found.c.external_id,
        )
        .values(same_job_id=found.c.same_job_id)
        .execution_options(synchronize_session=False)
    )


def _row(read: BoardRead, read_posting: ReadPosting) -> dict[str, object]:
    posting, traits = read_posting.posting, read_posting.traits
    return {
        "board_id": read.board.id,
        "external_id": posting.external_id,
        "company": posting.company,
        "title": posting.title,
        "locations": list(posting.locations),
        "markets": sorted(read_posting.places.markets),
        "has_unplaced_text": read_posting.places.has_unplaced_text,
        "workplace": posting.workplace,
        "description": posting.description,
        "experience_state": read_posting.experience.state,
        "experience_minimum_years": read_posting.experience.minimum_years,
        "experience_evidence": read_posting.experience.evidence,
        "stated_levels": list(traits.levels),
        "stated_workplaces": list(traits.workplaces),
        "stated_cities": None if traits.cities is None else list(traits.cities),
        "url": str(posting.url),
        "source_published_at": posting.published_at,
        "source_updated_at": posting.updated_at,
        "first_seen_at": read.started_at,
        "last_seen_at": read.started_at,
    }


async def _close_missing(
    session: AsyncSession, read: BoardRead, rejected: Sequence[RejectedPosting]
) -> int:
    rejected_ids = [posting.external_id for posting in rejected if posting.external_id is not None]
    if len(rejected_ids) < len(rejected):
        return 0
    missing = await session.scalars(
        select(JobPostingRecord.id).where(
            JobPostingRecord.board_id == read.board.id,
            JobPostingRecord.closed_at.is_(None),
            JobPostingRecord.last_seen_at < read.started_at,
            JobPostingRecord.external_id != all_(literal(rejected_ids, ARRAY(String))),
        )
    )
    return await _close(session, missing.all(), literal(read.started_at))


async def stop_watching(session: AsyncSession, board: JobBoardRecord) -> bool:
    """Closes what a locked board has open. Says whether that was anything."""
    if board.last_succeeded_at is None:
        await session.delete(board)
        return False
    board.watched = False
    still_open = await session.scalars(
        select(JobPostingRecord.id).where(
            JobPostingRecord.board_id == board.id, JobPostingRecord.closed_at.is_(None)
        )
    )
    return await _close(session, still_open.all(), func.clock_timestamp()) > 0


async def _close(
    session: AsyncSession, posting_ids: Sequence[UUID], closed_at: ColumnElement[datetime]
) -> int:
    # Postgres keeps every closed row in memory until the statement ends.
    for batch in batched(posting_ids, _BATCH_SIZE, strict=False):
        await session.execute(
            update(JobPostingRecord)
            .where(JobPostingRecord.id == any_(literal(list(batch), ARRAY(Uuid))))
            .values(closed_at=closed_at)
            .execution_options(synchronize_session=False)
        )
    return len(posting_ids)
