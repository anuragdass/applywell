from base64 import urlsafe_b64decode, urlsafe_b64encode
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from typing import Annotated, Final
from uuid import UUID

from pydantic import StringConstraints, TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db import job_decisions, open_jobs, profile_facts, skill_matches
from applywell.db.accounts import require_existing_account
from applywell.db.connection import Database
from applywell.db.job_decisions import JobNotFoundError
from applywell.schemas.career import Link, Skill
from applywell.schemas.job_fit import JobFit
from applywell.schemas.open_jobs import (
    AccountJob,
    FitRule,
    JobCopy,
    JobFilter,
    JobSummary,
    JobView,
    ListMoment,
    ListName,
    ListNews,
    NewsView,
    OpenJobsPage,
    OpenJobsPosition,
    ShownJob,
    SkillSearchState,
    WantedRole,
)
from applywell.schemas.profile import ConfirmedFact, FullName, JobPreferences, Market, Phone
from applywell.schemas.skills import AccountSkills
from applywell.schemas.time_worked import TimeWorked
from applywell.services.job_filter import job_filter_for, wanted_roles
from applywell.services.job_fit import fit_of, fit_rule, mismatch_of
from applywell.services.job_requirements import read_compared_requirements
from applywell.services.job_traits import accepted_traits, unknown_cities
from applywell.services.profile import chosen_markets, saved_job_preferences
from applywell.services.time_worked import time_worked

OPEN_JOBS_PAGE_SIZE: Final = 25
CURSOR_MAX_LENGTH: Final = 200
_LIST_OF_VIEW: Final[dict[JobView, ListName]] = {
    "matching": "fitting_jobs",
    "unfit": "unfit_jobs",
    "all": "all_jobs",
}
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


@dataclass(frozen=True)
class _Person:
    """What the jobs are set against."""

    confirmed: tuple[ConfirmedFact, ...]
    markets: tuple[Market, ...]
    preferences: JobPreferences | None
    roles: tuple[WantedRole, ...]
    skill_names: Mapping[UUID, str]
    matches: AccountSkills
    worked: TimeWorked
    today: date

    @property
    def can_be_matched(self) -> bool:
        return self.preferences is not None or bool(self.skill_names)

    @property
    def version(self) -> str:
        said = sorted(
            fact.value.model_dump_json()
            for fact in self.confirmed
            if not isinstance(fact.value, FullName | Phone | Link)
        )
        return sha256("\n".join(said).encode()).hexdigest()


async def _read_person(session: AsyncSession, account_id: UUID, today: date) -> _Person:
    await require_existing_account(session, account_id)
    confirmed = await profile_facts.list_confirmed_facts(session, account_id)
    markets = chosen_markets(confirmed)
    if not markets:
        raise NoMarketsChosenError
    preferences = saved_job_preferences(confirmed)
    return _Person(
        confirmed=confirmed,
        markets=markets,
        preferences=preferences,
        roles=() if preferences is None else await wanted_roles(session, preferences.roles),
        skill_names={
            fact.id: fact.value.name for fact in confirmed if isinstance(fact.value, Skill)
        },
        matches=await skill_matches.read_account_skills(session, account_id),
        worked=time_worked(confirmed, today),
        today=today,
    )


async def read_open_jobs(
    account_id: UUID,
    *,
    view: JobView = "matching",
    cursor: str | None = None,
    today: date,
    database: Database,
) -> OpenJobsPage:
    """The views "matching" and "unfit" start with the best jobs."""
    after = None if cursor is None else _position_in(cursor)
    async with database.consistent_reads() as session:
        person = await _read_person(session, account_id, today)
        shown_view = _view_for(person, view)
        if after is not None and after.list_name != _LIST_OF_VIEW[shown_view]:
            raise InvalidCursorError
        job_filter = await _filter_of(session, person, shown_view)
        moment = await open_jobs.read_moment(session, person.matches.matched_at)
        listing = await open_jobs.read_listing(
            session,
            account_id,
            job_filter,
            after=after,
            limit=OPEN_JOBS_PAGE_SIZE + 1,
        )
        shown = listing.jobs[:OPEN_JOBS_PAGE_SIZE]
        copies = await open_jobs.read_copies(
            session, account_id, person.markets, [item.same_job_id for item in shown]
        )
        fits = await _read_fits(session, account_id, person, [item.job.id for item in shown])
    more = len(listing.jobs) > OPEN_JOBS_PAGE_SIZE
    return OpenJobsPage(
        jobs=tuple(
            ShownJob(
                job=item.job,
                other_places=_other_places(item.job, item.same_job_id, copies),
                fit=fits[item.job.id],
            )
            for item in shown
        ),
        total=listing.total,
        left_out=listing.left_out,
        next_cursor=_cursor_at(shown[-1].position) if more else None,
        view=shown_view,
        preferences_saved=person.preferences is not None,
        by_skills=bool(person.skill_names),
        skill_search=_search_in(person, shown_view),
        moment=moment,
        profile_version=person.version,
        companies_avoided=bool(job_filter.avoided_companies),
        unknown_cities=unknown_cities(person.preferences),
    )


async def read_list_news(
    account_id: UUID, *, view: NewsView, since: ListMoment, today: date, database: Database
) -> ListNews:
    """What a list that was read before would show besides."""
    async with database.consistent_reads() as session:
        person = await _read_person(session, account_id, today)
        shown_view = _view_for(person, view)
        job_filter = await _filter_of(session, person, shown_view)
        new_jobs = await open_jobs.count_new_jobs(session, account_id, job_filter, since)
    return ListNews(
        new_jobs=new_jobs,
        skill_search=_search_in(person, shown_view),
        profile_version=person.version,
    )


def _view_for(person: _Person, view: JobView) -> JobView:
    return view if person.can_be_matched else "all"


async def _filter_of(session: AsyncSession, person: _Person, view: JobView) -> JobFilter:
    rule = await _fit_rule_of(session, person) if view != "all" else None
    job_filter = await job_filter_for(session, person.markets, person.preferences, fit=rule)
    return job_filter.model_copy(update={"left_out": view == "unfit"})


def _search_in(person: _Person, view: JobView) -> SkillSearchState:
    return "up_to_date" if view == "all" else _skill_search(person.confirmed, person.matches)


async def read_best_jobs(
    account_id: UUID, *, today: date, limit: int, database: Database
) -> tuple[UUID, ...]:
    """The first postings of the view "matching"; none for a person nothing is known of."""
    async with database.consistent_reads() as session:
        person = await _read_person(session, account_id, today)
        best = await _best_jobs(session, account_id, person, limit)
    return tuple(job.id for job in best)


async def read_best_fits(
    account_id: UUID, *, today: date, limit: int, database: Database
) -> tuple[ShownJob, ...]:
    """The same jobs, each with what speaks for and against it."""
    async with database.consistent_reads() as session:
        person = await _read_person(session, account_id, today)
        best = await _best_jobs(session, account_id, person, limit)
        fits = await _read_fits(session, account_id, person, [job.id for job in best])
    return tuple(ShownJob(job=job, fit=fits[job.id]) for job in best)


async def _best_jobs(
    session: AsyncSession, account_id: UUID, person: _Person, limit: int
) -> tuple[JobSummary, ...]:
    if not person.can_be_matched:
        return ()
    job_filter = await _filter_of(session, person, "matching")
    listing = await open_jobs.read_listing(session, account_id, job_filter, after=None, limit=limit)
    return tuple(item.job for item in listing.jobs)


async def _fit_rule_of(session: AsyncSession, person: _Person) -> FitRule:
    return fit_rule(
        person.roles,
        person.matches.skills,
        person.skill_names,
        open_postings=await open_jobs.count_open_postings(session),
        worked=person.worked,
    )


async def _read_fits(
    session: AsyncSession, account_id: UUID, person: _Person, job_ids: Sequence[UUID]
) -> dict[UUID, JobFit]:
    accepted = accepted_traits(person.preferences)
    signals = await open_jobs.read_signals(session, account_id, job_ids, person.roles, accepted)
    requirements = await read_compared_requirements(
        session, job_ids, person.confirmed, person.today
    )
    return {
        job_id: fit_of(
            found, person.roles, person.matches.skills, person.skill_names, person.worked
        ).model_copy(
            update={
                "mismatch": mismatch_of(found, accepted),
                "requirements": requirements.get(job_id),
            }
        )
        for job_id, found in signals.items()
    }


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


async def read_job(
    account_id: UUID, job_id: UUID, *, today: date, database: Database
) -> AccountJob:
    async with database.consistent_reads() as session:
        person = await _read_person(session, account_id, today)
        state = await job_decisions.read_job_state(session, account_id, job_id)
        job = await open_jobs.find_job(session, job_id, person.markets)
        same_job_id = await open_jobs.find_same_job_id(session, job_id)
        if job is None or same_job_id is None:
            raise JobNotFoundError
        copies = await open_jobs.read_copies(session, account_id, person.markets, [same_job_id])
        fits = await _read_fits(session, account_id, person, [job_id])
    return AccountJob(
        job=job,
        state=state,
        other_places=_other_places(job, same_job_id, copies),
        fit=fits[job_id],
    )


def _cursor_at(position: OpenJobsPosition) -> str:
    return urlsafe_b64encode(position.model_dump_json().encode()).decode("ascii")


def _position_in(cursor: str) -> OpenJobsPosition:
    try:
        encoded = _CURSOR_TEXT.validate_python(cursor)
        return OpenJobsPosition.model_validate_json(urlsafe_b64decode(encoded))
    except ValueError:
        raise InvalidCursorError from None
