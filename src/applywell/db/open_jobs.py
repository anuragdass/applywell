from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Text,
    all_,
    and_,
    exists,
    false,
    func,
    literal,
    or_,
    select,
    tuple_,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.job_decisions import counting_decision_of
from applywell.db.models import JOB_PUBLISHED_AT, JobBoardRecord, JobPostingRecord
from applywell.schemas.open_jobs import (
    JobFilter,
    JobSummary,
    ListedJob,
    OpenJobsPosition,
    RoleTerms,
    Spelling,
)
from applywell.schemas.profile import Market


async def count_open_jobs(session: AsyncSession, account_id: UUID, job_filter: JobFilter) -> int:
    query = (
        select(func.count())
        .select_from(JobPostingRecord)
        .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
        .where(*_open_and_undecided(account_id, job_filter))
    )
    return (await session.execute(query)).scalar_one()


async def list_open_jobs(
    session: AsyncSession,
    account_id: UUID,
    job_filter: JobFilter,
    *,
    after: OpenJobsPosition | None,
    limit: int,
) -> tuple[ListedJob, ...]:
    conditions = list(_open_and_undecided(account_id, job_filter))
    if after is not None:
        conditions.append(
            tuple_(JobPostingRecord.listed_at, JobPostingRecord.id)
            < (after.listed_at, after.job_id)
        )
    return await _read_jobs(session, job_filter.markets, conditions, limit=limit)


async def find_job(
    session: AsyncSession, job_id: UUID, markets: Sequence[Market]
) -> JobSummary | None:
    found = await _read_jobs(session, markets, (JobPostingRecord.id == job_id,), limit=1)
    return found[0].job if found else None


async def _read_jobs(
    session: AsyncSession,
    markets: Sequence[Market],
    conditions: Sequence[ColumnElement[bool]],
    *,
    limit: int,
) -> tuple[ListedJob, ...]:
    query = (
        select(
            JobPostingRecord.id,
            JobPostingRecord.title,
            func.coalesce(JobBoardRecord.company, JobPostingRecord.company).label("company"),
            JobPostingRecord.locations,
            and_(JobPostingRecord.has_unplaced_text, ~_in_any_of(markets)).label("place_unclear"),
            JobPostingRecord.workplace,
            JOB_PUBLISHED_AT.label("published_at"),
            JobPostingRecord.url,
            JobPostingRecord.listed_at,
        )
        .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
        .where(*conditions)
        .order_by(JobPostingRecord.listed_at.desc(), JobPostingRecord.id.desc())
        .limit(limit)
    )
    rows = await session.execute(query)
    return tuple(
        ListedJob(
            job=JobSummary(
                id=row.id,
                title=row.title,
                company=row.company,
                places=tuple(row.locations),
                place_unclear=row.place_unclear,
                workplace=row.workplace,
                published_at=row.published_at,
                url=row.url,
            ),
            position=OpenJobsPosition(
                list_name="open_jobs", listed_at=row.listed_at, job_id=row.id
            ),
        )
        for row in rows
    )


def _open_and_undecided(account_id: UUID, job_filter: JobFilter) -> tuple[ColumnElement[bool], ...]:
    conditions = [
        JobPostingRecord.closed_at.is_(None),
        or_(_in_any_of(job_filter.markets), JobPostingRecord.has_unplaced_text),
        ~exists().where(counting_decision_of(account_id)),
    ]
    if job_filter.roles is not None:
        conditions.append(_fits_a_role(job_filter.roles))
    if job_filter.avoided_companies:
        conditions.append(_company_not_in(job_filter.avoided_companies))
    return tuple(conditions)


def _fits_a_role(roles: Sequence[RoleTerms]) -> ColumnElement[bool]:
    return or_(false(), *(and_(*(or_(*map(_title_has, term)) for term in role)) for role in roles))


def _title_has(spelling: Spelling) -> ColumnElement[bool]:
    conditions = [JobPostingRecord.title_words.contains(list(spelling.words))]
    word = spelling.words[0]
    if spelling.not_right_after:
        before = "|".join(spelling.not_right_after)
        words = func.array_to_string(JobPostingRecord.title_words, " ")
        conditions.append(~words.regexp_match(rf"\m({before}) {word}\M"))
    if spelling.not_right_before:
        after = "|".join(spelling.not_right_before)
        # The title as written: a comma or a spaced dash in between ends the phrase.
        joined = rf"\m{word}s?(\s+|-)({after})s?\M"
        conditions.append(~JobPostingRecord.title.regexp_match(joined, flags="i"))
    return and_(*conditions)


def _company_not_in(keys: Sequence[str]) -> ColumnElement[bool]:
    company = func.coalesce(JobBoardRecord.company_key, JobPostingRecord.company_key, "")
    return company != all_(literal(list(keys), ARRAY(Text)))


def _in_any_of(markets: Sequence[Market]) -> ColumnElement[bool]:
    overlaps: ColumnElement[bool] = JobPostingRecord.markets.overlap(list(markets))
    return overlaps
