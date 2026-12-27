from base64 import urlsafe_b64decode, urlsafe_b64encode
from collections.abc import Sequence
from datetime import date
from typing import Annotated, Final
from uuid import UUID

from pydantic import StringConstraints, TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db import job_decisions, open_jobs, profile_facts, skill_matches
from applywell.db.accounts import require_existing_account
from applywell.db.connection import Database
from applywell.db.job_decisions import JobNotFoundError
from applywell.schemas.career import Skill
from applywell.schemas.open_jobs import (
    AccountJob,
    JobCopy,
    JobSummary,
    JobView,
    ListedJob,
    ListName,
    OpenJobsPage,
    OpenJobsPosition,
    ShownJob,
    SkillSearchState,
)
from applywell.schemas.profile import ConfirmedFact, Market
from applywell.schemas.skills import AccountSkills
from applywell.services.job_filter import job_filter_for, role_terms
from applywell.services.job_fit import fit_rule
from applywell.services.profile import chosen_markets, saved_job_preferences
from applywell.services.time_worked import time_worked

OPEN_JOBS_PAGE_SIZE: Final = 25
CURSOR_MAX_LENGTH: Final = 200
_LIST_OF_VIEW: Final[dict[JobView, ListName]] = {"matching": "fitting_jobs", "all": "all_jobs"}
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
    view: JobView = "matching",
    cursor: str | None = None,
    today: date,
    database: Database,
) -> OpenJobsPage:
    """The view "matching" holds the jobs that fit the person, the best first."""
    after = None if cursor is None else _position_in(cursor)
    async with database.consistent_reads() as session:
        confirmed = await _facts_of(session, account_id)
        markets = _markets_in(confirmed)
        preferences = saved_job_preferences(confirmed)
        skill_ids = frozenset(fact.id for fact in confirmed if isinstance(fact.value, Skill))
        shown_view: JobView = view if preferences is not None or skill_ids else "all"
        if after is not None and after.list_name != _LIST_OF_VIEW[shown_view]:
            raise InvalidCursorError
        matches = AccountSkills()
        rule = None
        if shown_view == "matching":
            matches = await skill_matches.read_account_skills(session, account_id)
            rule = fit_rule(
                () if preferences is None else await role_terms(session, preferences.roles),
                matches.skills,
                skill_ids,
                open_postings=await open_jobs.count_open_postings(session),
                worked=time_worked(confirmed, today),
            )
        job_filter = await job_filter_for(session, markets, preferences, fit=rule)
        listing = await open_jobs.read_listing(
            session,
            account_id,
            job_filter,
            after=after,
            limit=OPEN_JOBS_PAGE_SIZE + 1,
        )
        shown = listing.jobs[:OPEN_JOBS_PAGE_SIZE]
        copies = await open_jobs.read_copies(
            session, account_id, markets, [item.same_job_id for item in shown]
        )
    more = len(listing.jobs) > OPEN_JOBS_PAGE_SIZE
    return OpenJobsPage(
        jobs=tuple(_shown(item, copies, matches, skill_ids) for item in shown),
        total=listing.total,
        left_out_for_years=listing.left_out_for_years,
        next_cursor=_cursor_at(shown[-1].position) if more else None,
        view=shown_view,
        preferences_saved=preferences is not None,
        by_skills=bool(skill_ids),
        skill_search=_skill_search(confirmed, matches) if rule else "up_to_date",
        companies_avoided=bool(job_filter.avoided_companies),
    )


def _skill_search(confirmed: Sequence[ConfirmedFact], matches: AccountSkills) -> SkillSearchState:
    skills = tuple(fact for fact in confirmed if isinstance(fact.value, Skill))
    if not skills:
        return "up_to_date"
    # A postings refresh schedules a run too: only a skill that no run has looked for counts.
    if _not_looked_for(skills, matches) and (matches.scheduled or matches.failed_at is None):
        return "looking_up"
    return "up_to_date" if matches.failed_at is None else "failed"


def _not_looked_for(skills: Sequence[ConfirmedFact], matches: AccountSkills) -> bool:
    held = {fact_id for skill in matches.skills for fact_id in skill.fact_ids}
    # Beyond the cap on searches a skill is never held: then only a later one is still to come.
    since = matches.matched_at if matches.left_out else None
    return any(
        skill.id not in held and (since is None or skill.confirmed_at > since) for skill in skills
    )


def _shown(
    item: ListedJob,
    copies: Sequence[JobCopy],
    matches: AccountSkills,
    confirmed: frozenset[UUID],
) -> ShownJob:
    named = (matches.skills[position] for position in item.skill_positions)
    return ShownJob(
        job=item.job,
        other_places=_other_places(item.job, item.same_job_id, copies),
        title_fits=item.title_fits,
        # A skill removed since the last matching is still in it.
        skill_fact_ids=confirmed.intersection(
            fact_id for skill in named for fact_id in skill.fact_ids
        ),
        asks_more_years=item.asks_more_years,
    )


def _other_places(
    job: JobSummary, same_job_id: UUID, copies: Sequence[JobCopy]
) -> tuple[JobCopy, ...]:
    """One copy for each set of places the job's own posting does not name."""
    others: dict[tuple[str, ...], JobCopy] = {}
    for copy in copies:
        if copy.same_job_id != same_job_id or copy.posting_id == job.id:
            continue
        if copy.chosen or (copy.places != job.places and copy.places not in others):
            others[copy.places] = copy
    return tuple(others.values())


async def read_job(account_id: UUID, job_id: UUID, *, database: Database) -> AccountJob:
    async with database.consistent_reads() as session:
        markets = _markets_in(await _facts_of(session, account_id))
        state = await job_decisions.read_job_state(session, account_id, job_id)
        job = await open_jobs.find_job(session, job_id, markets)
        same_job_id = await open_jobs.find_same_job_id(session, job_id)
        if job is None or same_job_id is None:
            raise JobNotFoundError
        copies = await open_jobs.read_copies(session, account_id, markets, [same_job_id])
    return AccountJob(job=job, state=state, other_places=_other_places(job, same_job_id, copies))


async def _facts_of(session: AsyncSession, account_id: UUID) -> tuple[ConfirmedFact, ...]:
    await require_existing_account(session, account_id)
    return await profile_facts.list_confirmed_facts(session, account_id)


def _markets_in(confirmed: Sequence[ConfirmedFact]) -> tuple[Market, ...]:
    markets = chosen_markets(confirmed)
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
