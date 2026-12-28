"""The companies that people asked for, and what that means for the reading of their boards."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import and_, case, delete, exists, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.accounts import lock_account
from applywell.db.events import publish_event
from applywell.db.models import AddedCompanyRecord, JobBoardRecord, JobPostingRecord
from applywell.db.open_jobs import open_in
from applywell.schemas.added_companies import AddedCompany
from applywell.schemas.events import JobsChanged
from applywell.schemas.job_boards import CompanyName, JobBoardAddress
from applywell.schemas.profile import Market


async def watch_board(
    session: AsyncSession, address: JobBoardAddress, company: CompanyName
) -> UUID:
    """The board of a company, read from now on. A name that it already has stays."""
    watched = JobBoardRecord.watched
    offered = insert(JobBoardRecord).values(**address.model_dump(), company=company)
    written = await session.execute(
        offered.on_conflict_do_update(
            index_elements=[JobBoardRecord.platform, JobBoardRecord.region, JobBoardRecord.name],
            set_={
                JobBoardRecord.company.key: func.coalesce(
                    JobBoardRecord.company, offered.excluded.company
                ),
                JobBoardRecord.watched.key: True,
                JobBoardRecord.next_refresh_at.key: case(
                    (watched, JobBoardRecord.next_refresh_at), else_=func.now()
                ),
                JobBoardRecord.last_checked_at.key: case((watched, JobBoardRecord.last_checked_at)),
                JobBoardRecord.last_failure.key: case((watched, JobBoardRecord.last_failure)),
            },
        ).returning(JobBoardRecord.id)
    )
    return written.scalar_one()


async def count_added_companies(session: AsyncSession, account_id: UUID) -> int:
    counted = await session.execute(
        select(func.count())
        .select_from(AddedCompanyRecord)
        .where(AddedCompanyRecord.account_id == account_id)
    )
    return counted.scalar_one()


async def has_added(session: AsyncSession, account_id: UUID, address: JobBoardAddress) -> bool:
    found = await session.scalar(
        select(AddedCompanyRecord.board_id)
        .join(JobBoardRecord, JobBoardRecord.id == AddedCompanyRecord.board_id)
        .where(
            AddedCompanyRecord.account_id == account_id,
            JobBoardRecord.platform == address.platform,
            JobBoardRecord.region.is_not_distinct_from(address.region),
            JobBoardRecord.name == address.name,
        )
    )
    return found is not None


async def add_company(session: AsyncSession, account_id: UUID, board_id: UUID) -> None:
    session.add(AddedCompanyRecord(account_id=account_id, board_id=board_id))
    await session.flush()


async def remove_company(session: AsyncSession, account_id: UUID, board_id: UUID) -> bool:
    removed = await session.scalar(
        delete(AddedCompanyRecord)
        .where(AddedCompanyRecord.account_id == account_id, AddedCompanyRecord.board_id == board_id)
        .returning(AddedCompanyRecord.board_id)
    )
    return removed is not None


async def is_added_by_anyone(session: AsyncSession, board_id: UUID) -> bool:
    return bool(
        await session.scalar(select(exists().where(AddedCompanyRecord.board_id == board_id)))
    )


async def list_added_companies(
    session: AsyncSession, account_id: UUID, markets: Sequence[Market]
) -> tuple[AddedCompany, ...]:
    """By name, with how many jobs each has open, in all and in these countries."""
    jobs = func.count(JobPostingRecord.same_job_id.distinct())
    result = await session.execute(
        select(
            JobBoardRecord.id.label("board_id"),
            JobBoardRecord.company,
            JobBoardRecord.last_checked_at,
            JobBoardRecord.last_succeeded_at,
            JobBoardRecord.last_failure,
            jobs.label("open_jobs"),
            jobs.filter(*open_in(markets)).label("in_countries"),
        )
        .join(AddedCompanyRecord, AddedCompanyRecord.board_id == JobBoardRecord.id)
        .outerjoin(
            JobPostingRecord,
            and_(
                JobPostingRecord.board_id == JobBoardRecord.id,
                JobPostingRecord.closed_at.is_(None),
            ),
        )
        .where(AddedCompanyRecord.account_id == account_id)
        .group_by(JobBoardRecord.id)
        .order_by(func.lower(JobBoardRecord.company), JobBoardRecord.id)
    )
    return tuple(AddedCompany.model_validate(row) for row in result)


async def tell_who_added(session: AsyncSession, board_id: UUID) -> None:
    """Last in a transaction, since the writers of events take turns until it commits."""
    accounts = await session.scalars(
        select(AddedCompanyRecord.account_id)
        .where(AddedCompanyRecord.board_id == board_id)
        .order_by(AddedCompanyRecord.account_id)
    )
    for account_id in accounts.all():
        if await lock_account(session, account_id):
            await publish_event(session, account_id, JobsChanged())
