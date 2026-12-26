from base64 import urlsafe_b64decode, urlsafe_b64encode
from typing import Annotated, Final
from uuid import UUID

from pydantic import StringConstraints, TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db import job_decisions, open_jobs, profile_facts
from applywell.db.accounts import require_account
from applywell.db.connection import Database
from applywell.db.job_decisions import JobNotFoundError
from applywell.schemas.open_jobs import AccountJob, OpenJobsPage, OpenJobsPosition
from applywell.schemas.profile import Market
from applywell.services.profile import chosen_markets

OPEN_JOBS_PAGE_SIZE: Final = 25
CURSOR_MAX_LENGTH: Final = 200
_CURSOR_TEXT: Final[TypeAdapter[str]] = TypeAdapter(
    Annotated[
        str,
        StringConstraints(max_length=CURSOR_MAX_LENGTH, pattern=r"^[A-Za-z0-9_-]+={0,2}$"),
    ]
)


class InvalidCursorError(Exception):
    def __init__(self) -> None:
        super().__init__("this is not a cursor of the list of open jobs")


class NoMarketsChosenError(Exception):
    def __init__(self) -> None:
        super().__init__("the account has not chosen its countries")


async def read_open_jobs(
    account_id: UUID,
    *,
    cursor: str | None = None,
    database: Database,
) -> OpenJobsPage:
    after = None if cursor is None else _position_in(cursor)
    async with database.consistent_reads() as session:
        markets = await _markets_of(session, account_id)
        listed = await open_jobs.list_open_jobs(
            session, account_id, markets, after=after, limit=OPEN_JOBS_PAGE_SIZE + 1
        )
        total = await open_jobs.count_open_jobs(session, account_id, markets)
    shown = listed[:OPEN_JOBS_PAGE_SIZE]
    return OpenJobsPage(
        jobs=tuple(item.job for item in shown),
        total=total,
        next_cursor=_cursor_at(shown[-1].position) if len(listed) > OPEN_JOBS_PAGE_SIZE else None,
    )


async def read_job(account_id: UUID, job_id: UUID, *, database: Database) -> AccountJob:
    async with database.consistent_reads() as session:
        markets = await _markets_of(session, account_id)
        state = await job_decisions.read_job_state(session, account_id, job_id)
        job = await open_jobs.find_job(session, job_id, markets)
    if job is None:
        raise JobNotFoundError
    return AccountJob(job=job, state=state)


async def _markets_of(session: AsyncSession, account_id: UUID) -> tuple[Market, ...]:
    await require_account(session, account_id)
    markets = chosen_markets(await profile_facts.list_confirmed_facts(session, account_id))
    if not markets:
        raise NoMarketsChosenError
    return markets


def _cursor_at(position: OpenJobsPosition) -> str:
    return urlsafe_b64encode(position.model_dump_json().encode()).decode("ascii")


def _position_in(cursor: str) -> OpenJobsPosition:
    try:
        encoded = _CURSOR_TEXT.validate_python(cursor)
        return OpenJobsPosition.model_validate_json(urlsafe_b64decode(encoded))
    except ValueError:
        raise InvalidCursorError from None
