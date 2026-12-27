from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import (
    CTE,
    ColumnElement,
    Integer,
    Interval,
    Subquery,
    Text,
    all_,
    and_,
    case,
    cast,
    column,
    distinct,
    exists,
    false,
    func,
    literal,
    or_,
    select,
    true,
    tuple_,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.roles import TypedColumnsClauseRole

from applywell.db.job_decisions import counting_decision_of
from applywell.db.models import (
    JOB_PUBLISHED_AT,
    JobBoardRecord,
    JobPostingRecord,
    SkillMatchRecord,
)
from applywell.schemas.open_jobs import (
    FitRule,
    JobFilter,
    JobSummary,
    ListedJob,
    ListName,
    OpenJobsPosition,
    OpenListing,
    RoleTerms,
    Spelling,
)
from applywell.schemas.profile import Market


async def count_open_postings(session: AsyncSession) -> int:
    query = (
        select(func.count())
        .select_from(JobPostingRecord)
        .where(JobPostingRecord.closed_at.is_(None))
    )
    return (await session.execute(query)).scalar_one()


async def read_listing(
    session: AsyncSession,
    account_id: UUID,
    job_filter: JobFilter,
    *,
    after: OpenJobsPosition | None,
    limit: int,
) -> OpenListing:
    """The jobs of one page and the counts of the whole list, read in one statement."""
    rule = job_filter.fit
    if rule is None:
        conditions = _open_and_undecided(account_id, job_filter)
        counts = (
            select(func.count().label("total"), literal(0).label("left_out"))
            .select_from(JobPostingRecord)
            .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
            .where(*conditions)
            .subquery("counts")
        )
        if after is not None:
            position = tuple_(JobPostingRecord.listed_at, JobPostingRecord.id)
            conditions += (position < (after.ranked_at, after.job_id),)
        listed = _newest(conditions, limit=limit)
        return await _read(session, account_id, job_filter, listed, counts)
    fitting = _fitting(account_id, job_filter, rule)
    within = _within_reach(fitting.c.minimum_years, rule)
    counts = (
        select(
            func.count().filter(within).label("total"),
            func.count().filter(~within).label("left_out"),
        )
        .select_from(fitting)
        .subquery("counts")
    )
    best = _best(fitting, rule, after=after, limit=limit)
    return await _read(session, account_id, job_filter, best, counts)


async def find_job(
    session: AsyncSession, job_id: UUID, markets: Sequence[Market]
) -> JobSummary | None:
    query = (
        select(*_summary_columns(markets))
        .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
        .where(JobPostingRecord.id == job_id)
    )
    row = (await session.execute(query)).one_or_none()
    return None if row is None else _summary(row)


def _summary_columns(markets: Sequence[Market]) -> tuple[TypedColumnsClauseRole[object], ...]:
    """Labelled as the fields of `JobSummary` are named."""
    return (
        JobPostingRecord.id.label("id"),
        JobPostingRecord.title.label("title"),
        func.coalesce(JobBoardRecord.company, JobPostingRecord.company).label("company"),
        JobPostingRecord.locations.label("places"),
        and_(JobPostingRecord.has_unplaced_text, ~_in_any_of(markets)).label("place_unclear"),
        JobPostingRecord.workplace.label("workplace"),
        JOB_PUBLISHED_AT.label("published_at"),
        JobPostingRecord.url.label("url"),
    )


def _summary(row: object) -> JobSummary:
    return JobSummary.model_validate(row, from_attributes=True)


def _newest(conditions: Sequence[ColumnElement[bool]], *, limit: int) -> Subquery:
    return (
        select(
            JobPostingRecord.id,
            JobPostingRecord.listed_at.label("ranked_at"),
            false().label("title_fits"),
            false().label("asks_more_years"),
        )
        .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
        .where(*conditions)
        .order_by(JobPostingRecord.listed_at.desc(), JobPostingRecord.id.desc())
        .limit(limit)
        .subquery("listed")
    )


def _best(fitting: CTE, rule: FitRule, *, after: OpenJobsPosition | None, limit: int) -> Subquery:
    title_days = case((fitting.c.title_fits, rule.title_newer_by.days), else_=0)
    skills = func.least(fitting.c.rare_skills, rule.skills_counted)
    days = cast(title_days + rule.skill_newer_by.days * skills, Integer)
    newer_by = func.make_interval(0, 0, 0, days, type_=Interval())
    ranked_at = fitting.c.listed_at + newer_by
    conditions = [_within_reach(fitting.c.minimum_years, rule)]
    if after is not None:
        conditions.append(tuple_(ranked_at, fitting.c.id) < (after.ranked_at, after.job_id))
    return (
        select(
            fitting.c.id,
            ranked_at.label("ranked_at"),
            fitting.c.title_fits,
            _asks_more(fitting.c.minimum_years, rule).label("asks_more_years"),
        )
        .where(*conditions)
        .order_by(ranked_at.desc(), fitting.c.id.desc())
        .limit(limit)
        .subquery("listed")
    )


async def _read(
    session: AsyncSession,
    account_id: UUID,
    job_filter: JobFilter,
    listed: Subquery,
    counts: Subquery,
) -> OpenListing:
    list_name: ListName = "all_jobs"
    own_matches: ColumnElement[bool] = false()
    if job_filter.fit is not None:
        list_name = "fitting_jobs"
        own_matches = SkillMatchRecord.account_id == account_id
    result = await session.execute(
        select(
            *_summary_columns(job_filter.markets),
            listed.c.ranked_at,
            listed.c.title_fits,
            SkillMatchRecord.positions,
            listed.c.asks_more_years,
            counts.c.total,
            counts.c.left_out,
        )
        # From the counts, which are one row also where the page is empty.
        .select_from(counts)
        .outerjoin(listed, true())
        .outerjoin(JobPostingRecord, JobPostingRecord.id == listed.c.id)
        .outerjoin(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
        .outerjoin(
            SkillMatchRecord,
            and_(own_matches, SkillMatchRecord.posting_id == listed.c.id),
        )
        .order_by(listed.c.ranked_at.desc(), listed.c.id.desc())
    )
    rows = result.all()
    return OpenListing(
        jobs=tuple(
            ListedJob(
                job=_summary(row),
                position=OpenJobsPosition(
                    list_name=list_name, ranked_at=row.ranked_at, job_id=row.id
                ),
                title_fits=row.title_fits,
                skill_positions=tuple(row.positions or ()),
                asks_more_years=row.asks_more_years,
            )
            for row in rows
            if row.id is not None
        ),
        total=rows[0].total,
        left_out_for_years=rows[0].left_out,
    )


def _fitting(account_id: UUID, job_filter: JobFilter, rule: FitRule) -> CTE:
    """The postings that fit by title or by skills, whatever years they ask for."""
    named = _rare_skills_named(account_id, rule)
    read = (
        select(
            JobPostingRecord.id,
            JobPostingRecord.listed_at,
            JobPostingRecord.experience_minimum_years.label("minimum_years"),
            _fits_a_role(rule.roles).label("title_fits"),
            func.coalesce(named.c.skills, 0).label("rare_skills"),
        )
        .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
        .outerjoin(named, named.c.posting_id == JobPostingRecord.id)
        .where(*_open_and_undecided(account_id, job_filter))
        # Without this the filter below would read every title a second time.
        .offset(0)
        .subquery("read")
    )
    return (
        select(read).where(or_(read.c.title_fits, read.c.rare_skills >= rule.enough)).cte("fitting")
    )


def _rare_skills_named(account_id: UUID, rule: FitRule) -> Subquery:
    """How many of the written skills that count each matched posting names."""
    rare = (
        func.unnest(
            literal(list(rule.written_skill_of_position), ARRAY(Integer)),
            literal(list(rule.written_skill_of_position.values()), ARRAY(Integer)),
        )
        .table_valued(column("position", Integer), column("skill", Integer))
        .render_derived(name="rare")
    )
    named = (
        func.unnest(SkillMatchRecord.positions)
        .table_valued(column("position", Integer))
        .render_derived(name="named")
        .lateral()
    )
    return (
        select(SkillMatchRecord.posting_id, func.count(distinct(rare.c.skill)).label("skills"))
        .select_from(SkillMatchRecord)
        .join(named, true())
        .join(rare, rare.c.position == named.c.position)
        .where(SkillMatchRecord.account_id == account_id)
        .group_by(SkillMatchRecord.posting_id)
        .subquery("skills_named")
    )


def _within_reach(minimum_years: ColumnElement[float | None], rule: FitRule) -> ColumnElement[bool]:
    if rule.asked_years_at_most is None:
        return true()
    return or_(minimum_years.is_(None), minimum_years <= rule.asked_years_at_most)


def _asks_more(minimum_years: ColumnElement[float | None], rule: FitRule) -> ColumnElement[bool]:
    if rule.own_years is None:
        return false()
    return func.coalesce(minimum_years > rule.own_years, false())


def _open_and_undecided(account_id: UUID, job_filter: JobFilter) -> tuple[ColumnElement[bool], ...]:
    conditions = [
        JobPostingRecord.closed_at.is_(None),
        or_(_in_any_of(job_filter.markets), JobPostingRecord.has_unplaced_text),
        ~exists().where(counting_decision_of(account_id)),
    ]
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
