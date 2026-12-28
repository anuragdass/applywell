from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CTE,
    ColumnElement,
    FromClause,
    Integer,
    Interval,
    Select,
    Subquery,
    Text,
    Uuid,
    all_,
    and_,
    any_,
    case,
    cast,
    column,
    distinct,
    false,
    func,
    literal,
    null,
    or_,
    select,
    true,
    tuple_,
)
from sqlalchemy.dialects.postgresql import ARRAY, distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.roles import TypedColumnsClauseRole

from applywell.db.job_decisions import decided_jobs, decision_counts
from applywell.db.models import (
    JOB_PUBLISHED_AT,
    JobBoardRecord,
    JobDecisionRecord,
    JobPostingRecord,
    PostingVerdictRecord,
    SkillMatchRecord,
)
from applywell.db.submission_guard import jobs_applied_to
from applywell.schemas.job_fit import PostingSignals
from applywell.schemas.job_traits import AcceptedTraits
from applywell.schemas.jobs import APPLIED_BY_HAND
from applywell.schemas.open_jobs import (
    FitRule,
    JobCopy,
    JobFilter,
    JobSummary,
    ListedJob,
    ListMoment,
    ListName,
    OpenJobsPosition,
    OpenListing,
    Spelling,
    WantedRole,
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
        listable = _newest(conditions).subquery("listable")
        counts = select(
            func.count(distinct(listable.c.same_job_id)).label("total"),
            literal(0).label("left_out"),
        ).subquery("counts")
        listed = _page_of(_newest(conditions), after=after, limit=limit)
        return await _read(session, job_filter, listed, counts)
    fitting = _fitting(account_id, job_filter, rule)
    kept = _kept(fitting, rule)
    jobs = func.count(distinct(fitting.c.same_job_id))
    left_out = jobs - jobs.filter(kept)
    counts = (
        select(
            (left_out if job_filter.left_out else jobs.filter(kept)).label("total"),
            left_out.label("left_out"),
        )
        .select_from(fitting)
        .subquery("counts")
    )
    # A job is kept when one of its copies is.
    shown = (
        fitting.c.same_job_id.not_in(select(fitting.c.same_job_id).where(kept))
        if job_filter.left_out
        else kept
    )
    best = _page_of(_best(fitting, rule).where(shown), after=after, limit=limit)
    return await _read(session, job_filter, best, counts)


async def count_new_jobs(
    session: AsyncSession, account_id: UUID, job_filter: JobFilter, since: ListMoment
) -> int:
    """The jobs of the list that it did not hold at that moment, in any place."""
    rule = job_filter.fit
    listed: FromClause
    if rule is None:
        listed = _newest(_open_and_undecided(account_id, job_filter)).subquery("listed")
        held = _stored_by(listed.c.id, since.read_at)
    else:
        fitting = _fitting(account_id, job_filter, rule)
        listed = select(fitting).where(_kept(fitting, rule)).subquery("listed")
        held = case(
            (listed.c.title_fits, _stored_by(listed.c.id, since.read_at)),
            else_=_stored_by(listed.c.id, since.matched_at),
        )
    jobs = func.count(distinct(listed.c.same_job_id))
    counted = await session.execute(select(jobs - jobs.filter(held)))
    return counted.scalar_one()


async def read_moment(session: AsyncSession, matched_at: datetime | None) -> ListMoment:
    now = await session.execute(select(func.now()))
    return ListMoment(read_at=now.scalar_one(), matched_at=matched_at)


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


async def find_same_job_id(session: AsyncSession, posting_id: UUID) -> UUID | None:
    return await session.scalar(
        select(JobPostingRecord.same_job_id).where(JobPostingRecord.id == posting_id)
    )


async def read_copies(
    session: AsyncSession,
    account_id: UUID,
    markets: Sequence[Market],
    same_job_ids: Sequence[UUID],
) -> tuple[JobCopy, ...]:
    """The open postings of these jobs in the countries, the newest first."""
    chosen = and_(
        JobDecisionRecord.account_id == account_id,
        JobDecisionRecord.posting_id == JobPostingRecord.id,
        JobDecisionRecord.decision == "apply",
        decision_counts(),
    )
    result = await session.execute(
        select(
            JobPostingRecord.id.label("posting_id"),
            JobPostingRecord.same_job_id,
            JobPostingRecord.locations.label("places"),
            JobDecisionRecord.decision.is_not(None).label("chosen"),
        )
        .outerjoin(JobDecisionRecord, chosen)
        .where(
            JobPostingRecord.same_job_id == any_(literal(list(same_job_ids), ARRAY(Uuid))),
            *open_in(markets),
        )
        .order_by(JobPostingRecord.listed_at.desc(), JobPostingRecord.id.desc())
    )
    return tuple(JobCopy.model_validate(row, from_attributes=True) for row in result)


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
        JobBoardRecord.platform.in_(APPLIED_BY_HAND).label("by_hand_only"),
    )


def _summary(row: object) -> JobSummary:
    return JobSummary.model_validate(row, from_attributes=True)


async def read_signals(
    session: AsyncSession,
    account_id: UUID,
    posting_ids: Sequence[UUID],
    roles: Sequence[WantedRole],
    accepted: AcceptedTraits,
) -> dict[UUID, PostingSignals]:
    fitting_roles = [(_fits(role), position) for position, role in enumerate(roles)]
    result = await session.execute(
        select(
            JobPostingRecord.id.label("posting_id"),
            (case(*fitting_roles) if fitting_roles else null()).label("role_position"),
            func.coalesce(SkillMatchRecord.positions, literal([], ARRAY(Integer))).label(
                "skill_positions"
            ),
            JobPostingRecord.experience_state,
            JobPostingRecord.experience_minimum_years.label("minimum_years"),
            JobPostingRecord.experience_evidence.label("evidence"),
            JobPostingRecord.stated_levels,
            JobPostingRecord.stated_workplaces,
            _level_accepted(accepted).label("level_accepted"),
            _workplace_accepted(accepted).label("workplace_accepted"),
            _city_accepted(accepted).label("city_accepted"),
        )
        .outerjoin(
            SkillMatchRecord,
            and_(
                SkillMatchRecord.account_id == account_id,
                SkillMatchRecord.posting_id == JobPostingRecord.id,
            ),
        )
        .where(JobPostingRecord.id == any_(literal(list(posting_ids), ARRAY(Uuid))))
    )
    found = [PostingSignals.model_validate(row, from_attributes=True) for row in result]
    return {signals.posting_id: signals for signals in found}


type _Ranked = Select[UUID, UUID, datetime]


def _page_of(ranked: _Ranked, *, after: OpenJobsPosition | None, limit: int) -> Subquery:
    """Each job once, where its best copy stands."""
    copies = ranked.subquery("copies")
    best = (
        select(copies)
        .ext(distinct_on(copies.c.same_job_id))
        .order_by(copies.c.same_job_id, copies.c.ranked_at.desc(), copies.c.id.desc())
        .subquery("best")
    )
    page = select(best).order_by(best.c.ranked_at.desc(), best.c.id.desc()).limit(limit)
    if after is not None:
        page = page.where(tuple_(best.c.ranked_at, best.c.id) < (after.ranked_at, after.job_id))
    return page.subquery("listed")


def _newest(conditions: Sequence[ColumnElement[bool]]) -> _Ranked:
    return (
        select(
            JobPostingRecord.id,
            JobPostingRecord.same_job_id,
            JobPostingRecord.listed_at.label("ranked_at"),
        )
        .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
        .where(*conditions)
    )


def _best(fitting: CTE, rule: FitRule) -> _Ranked:
    title_days = case((fitting.c.title_fits, rule.title_newer_by.days), else_=0)
    skills = func.least(fitting.c.rare_skills, rule.skills_counted)
    days = cast(title_days + rule.skill_newer_by.days * skills, Integer)
    newer_by = func.make_interval(0, 0, 0, days, type_=Interval())
    return select(
        fitting.c.id,
        fitting.c.same_job_id,
        (fitting.c.listed_at + newer_by).label("ranked_at"),
    )


async def _read(
    session: AsyncSession,
    job_filter: JobFilter,
    listed: Subquery,
    counts: Subquery,
) -> OpenListing:
    list_name = _name_of_list(job_filter)
    result = await session.execute(
        select(
            *_summary_columns(job_filter.markets),
            listed.c.same_job_id,
            listed.c.ranked_at,
            counts.c.total,
            counts.c.left_out,
        )
        # From the counts, which are one row also where the page is empty.
        .select_from(counts)
        .outerjoin(listed, true())
        .outerjoin(JobPostingRecord, JobPostingRecord.id == listed.c.id)
        .outerjoin(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
        .order_by(listed.c.ranked_at.desc(), listed.c.id.desc())
    )
    rows = result.all()
    return OpenListing(
        jobs=tuple(
            ListedJob(
                job=_summary(row),
                same_job_id=row.same_job_id,
                position=OpenJobsPosition(
                    list_name=list_name, ranked_at=row.ranked_at, job_id=row.id
                ),
            )
            for row in rows
            if row.id is not None
        ),
        total=rows[0].total,
        left_out=rows[0].left_out,
    )


def _kept(fitting: CTE, rule: FitRule) -> ColumnElement[bool]:
    return and_(
        _within_reach(fitting.c.minimum_years, rule), ~fitting.c.ruled_out, fitting.c.accepted
    )


def _stored_by(posting_id: ColumnElement[UUID], moment: datetime | None) -> ColumnElement[bool]:
    return false() if moment is None else func.uuid_extract_timestamp(posting_id) <= moment


def _name_of_list(job_filter: JobFilter) -> ListName:
    if job_filter.fit is None:
        return "all_jobs"
    return "unfit_jobs" if job_filter.left_out else "fitting_jobs"


def _fitting(account_id: UUID, job_filter: JobFilter, rule: FitRule) -> CTE:
    """The postings that fit by title or by skills, whatever else they ask for."""
    named = _rare_skills_named(account_id, rule)
    read = (
        select(
            JobPostingRecord.id,
            JobPostingRecord.same_job_id,
            JobPostingRecord.listed_at,
            JobPostingRecord.experience_minimum_years.label("minimum_years"),
            _fits_a_role(rule.roles).label("title_fits"),
            func.coalesce(named.c.skills, 0).label("rare_skills"),
            func.coalesce(PostingVerdictRecord.ruled_out, false()).label("ruled_out"),
            and_(
                _level_accepted(job_filter.accepted),
                _workplace_accepted(job_filter.accepted),
                _city_accepted(job_filter.accepted),
            ).label("accepted"),
        )
        .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
        .outerjoin(named, named.c.posting_id == JobPostingRecord.id)
        .outerjoin(
            PostingVerdictRecord,
            and_(
                PostingVerdictRecord.account_id == account_id,
                PostingVerdictRecord.text_key == JobPostingRecord.text_key,
            ),
        )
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


def _level_accepted(accepted: AcceptedTraits) -> ColumnElement[bool]:
    return _states_nothing_else(JobPostingRecord.stated_levels, accepted.levels)


def _workplace_accepted(accepted: AcceptedTraits) -> ColumnElement[bool]:
    return _states_nothing_else(JobPostingRecord.stated_workplaces, accepted.workplaces)


def _states_nothing_else(
    stated: InstrumentedAttribute[list[str]], accepted: Sequence[str]
) -> ColumnElement[bool]:
    if not accepted:
        return true()
    return or_(func.cardinality(stated) == 0, stated.overlap(list(accepted)))


def _city_accepted(accepted: AcceptedTraits) -> ColumnElement[bool]:
    if not accepted.cities:
        return true()
    cities = JobPostingRecord.stated_cities
    done_from_anywhere = (
        JobPostingRecord.stated_workplaces.contains(["remote"])
        if "remote" in accepted.workplaces
        else false()
    )
    return or_(cities.is_(None), cities.overlap(list(accepted.cities)), done_from_anywhere)


def _open_and_undecided(account_id: UUID, job_filter: JobFilter) -> tuple[ColumnElement[bool], ...]:
    conditions = [
        *open_in(job_filter.markets),
        JobPostingRecord.same_job_id.not_in(decided_jobs(account_id)),
        JobPostingRecord.same_job_id.not_in(jobs_applied_to(account_id)),
    ]
    if job_filter.avoided_companies:
        conditions.append(_company_not_in(job_filter.avoided_companies))
    return tuple(conditions)


def open_in(markets: Sequence[Market]) -> tuple[ColumnElement[bool], ...]:
    return (
        JobPostingRecord.closed_at.is_(None),
        or_(_in_any_of(markets), JobPostingRecord.has_unplaced_text),
    )


def _fits_a_role(roles: Sequence[WantedRole]) -> ColumnElement[bool]:
    return or_(false(), *map(_fits, roles))


def _fits(role: WantedRole) -> ColumnElement[bool]:
    return and_(*(or_(*map(_title_has, term)) for term in role.terms))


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
