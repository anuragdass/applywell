import asyncio
from dataclasses import replace
from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete

from applywell.config import Settings
from applywell.db import skill_matches
from applywell.db.connection import Database
from applywell.db.models import AccountRecord
from applywell.schemas.career import Job as WorkedJob
from applywell.schemas.career import Skill
from applywell.schemas.job_fit import JobFit, YearsAsked
from applywell.schemas.open_jobs import JobView, OpenJobsPage, ShownJob, SkillSearchState
from applywell.schemas.profile import JobPreferences
from applywell.schemas.resume_facts import PartialDate
from applywell.services import job_fit, open_jobs
from applywell.services.open_jobs import InvalidCursorError, read_job, read_open_jobs
from applywell.services.profile import (
    add_facts,
    confirm_fact,
    remove_fact,
    save_job_preferences,
    save_user_fact,
)
from tests.conftest import add_account
from tests.services.test_open_jobs import (
    TODAY,
    Job,
    add_board,
    add_job,
    choose,
    days_before,
    decide,
    titles,
)
from tests.services.test_skill_matching import run_due

ELSEWHERE = Job(markets=(), description="Sweeping.")


@pytest.fixture
async def board_id(database: Database) -> UUID:
    board = await add_board(database, "example-orchard", "Example Orchard")
    # Enough other postings for a skill that few name to be rare.
    for _ in range(100):
        await add_job(database, board, "Sweeper", ELSEWHERE)
    return board


@pytest.fixture
async def person(database: Database, account_id: UUID) -> UUID:
    await choose(database, account_id, "us")
    return account_id


async def has_skills(database: Database, account_id: UUID, *names: str) -> list[UUID]:
    added = await add_facts(
        account_id, [Skill(name=name) for name in names], since=None, database=database
    )
    return [fact.id for fact in added.added]


async def wants(database: Database, account_id: UUID, role: str, *avoid: str) -> None:
    preferences = JobPreferences(
        roles=(role,),
        workplaces=frozenset({"onsite"}),
        open_to_relocation=False,
        companies_to_avoid=avoid,
    )
    await save_job_preferences(account_id, preferences, database=database)


async def worked_since(
    database: Database, account_id: UUID, year: int, month: int | None = None
) -> None:
    job = WorkedJob(title="Gardener", start=PartialDate(year=year, month=month), current=True)
    await save_user_fact(account_id, job, database=database)


def naming(names: str, *, age: int = 1) -> Job:
    return Job(description=names, published=days_before(age))


async def listed(
    database: Database,
    account_id: UUID,
    view: JobView = "matching",
    cursor: str | None = None,
    today: date = TODAY,
) -> OpenJobsPage:
    return await read_open_jobs(
        account_id, view=view, cursor=cursor, today=today, database=database
    )


def short_of_years(shown: ShownJob) -> bool:
    return shown.fit.years is not None and shown.fit.years.comparison == "short"


async def every_page(database: Database, account_id: UUID) -> list[ShownJob]:
    page = await listed(database, account_id)
    jobs = list(page.jobs)
    while page.next_cursor is not None:
        page = await listed(database, account_id, cursor=page.next_cursor)
        jobs.extend(page.jobs)
    return jobs


@pytest.mark.parametrize(
    "trade",
    [
        ("Nurse", "wound care", "medication administration", "Ward Sister"),
        ("Accountant", "month-end close", "general ledger", "Books Keeper"),
        ("Electrician", "motor controls", "conduit bending", "Panel Fitter"),
    ],
)
async def test_a_job_of_another_title_is_listed_when_it_names_two_rare_skills(
    database: Database,
    settings: Settings,
    person: UUID,
    board_id: UUID,
    trade: tuple[str, str, str, str],
) -> None:
    role, first, second, other_title = trade
    await wants(database, person, role)
    await has_skills(database, person, first, second)
    await add_job(database, board_id, role, naming("Nothing more.", age=1))
    await add_job(database, board_id, other_title, naming(f"You know {first} and {second}.", age=2))
    await add_job(database, board_id, "One skill", naming(f"You know {first}.", age=3))
    await run_due(database, settings)

    page = await listed(database, person)

    assert [(shown.job.title, shown.fit.role, set(shown.fit.skills)) for shown in page.jobs] == [
        (role, role, set()),
        (other_title, None, {first, second}),
    ]
    assert (page.total, page.by_skills, page.skill_search) == (2, True, "up_to_date")


async def test_a_skill_that_many_postings_name_proves_nothing(
    database: Database, settings: Settings, person: UUID, board_id: UUID
) -> None:
    await has_skills(database, person, "food safety", "wound care", "motor controls")
    for _ in range(20):
        await add_job(database, board_id, "Sweeper", replace(ELSEWHERE, description="food safety"))
    await add_job(database, board_id, "Common and rare", naming("food safety and wound care"))
    await add_job(database, board_id, "Two rare", naming("food safety, wound care, motor controls"))
    await run_due(database, settings)

    page = await listed(database, person)

    [shown] = page.jobs
    assert shown.job.title == "Two rare"
    assert set(shown.fit.skills[:2]) == {"wound care", "motor controls"}
    assert shown.fit.skills[2:] == ("food safety",)


async def test_the_best_fits_come_first_and_age_counts_against_an_equal_fit(
    database: Database, settings: Settings, person: UUID, board_id: UUID
) -> None:
    await wants(database, person, "Gardener")
    await has_skills(database, person, "wound care", "motor controls")
    both = "wound care and motor controls"
    await add_job(database, board_id, "Gardener of skills", naming(both, age=50))
    await add_job(database, board_id, "Gardener", naming("Plain.", age=50))
    await add_job(database, board_id, "Skills today", naming(both, age=1))
    await add_job(database, board_id, "Skills long ago", naming(both, age=200))
    await add_job(database, board_id, "Gardener long ago", naming("Plain.", age=200))
    await run_due(database, settings)

    page = await listed(database, person)

    assert titles(page) == [
        "Gardener of skills",
        "Skills today",
        "Gardener",
        "Gardener long ago",
        "Skills long ago",
    ]


async def test_every_job_is_reached_once_from_page_to_page_even_with_equal_ranks(
    database: Database,
    settings: Settings,
    person: UUID,
    board_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(open_jobs, "OPEN_JOBS_PAGE_SIZE", 2)
    await wants(database, person, "Gardener")
    await has_skills(database, person, "wound care", "motor controls")
    by_title = [UUID(int=number) for number in (1, 2, 4, 5, 6)]
    by_skills = UUID(int=3)
    for job_id in by_title:
        job = replace(naming("Plain.", age=41), job_id=job_id)
        await add_job(database, board_id, "Gardener", job)
    # Two skills count for twenty days and a title for sixty: 40 days apart is a tie.
    both = replace(naming("wound care, motor controls", age=1), job_id=by_skills)
    await add_job(database, board_id, "By skills", both)
    await run_due(database, settings)

    jobs = await every_page(database, person)

    assert [shown.job.id.int for shown in jobs] == [6, 5, 4, 3, 2, 1]


@pytest.mark.parametrize(
    "case",
    [
        ((2024, 4), None, False),
        ((2024, 4), 2.0, False),
        ((2024, 4), 2.5, True),
        ((2024, 4), 3.0, True),
        ((2024, 4), 3.5, None),
        ((2024, 10), 1.5, False),
        ((2024, 10), 2.5, True),
        ((2024, 10), 3.0, None),
        ((2024, None), 3.0, True),
    ],
    ids=str,
)
async def test_a_job_asking_more_than_a_year_above_is_left_out_and_counted(
    database: Database,
    person: UUID,
    board_id: UUID,
    case: tuple[tuple[int, int | None], float | None, bool | None],
) -> None:
    since, asks, listed_as = case
    await wants(database, person, "Gardener")
    await worked_since(database, person, *since)
    await add_job(database, board_id, "Gardener", replace(naming("Plain."), asks_years=asks))

    page = await listed(database, person)
    every = await listed(database, person, "all")

    assert [short_of_years(shown) for shown in page.jobs] == (
        [] if listed_as is None else [listed_as]
    )
    assert (page.total, page.left_out_for_years) == ((0, 1) if listed_as is None else (1, 0))
    assert (every.total, every.left_out_for_years) == (1, 0)


@pytest.mark.parametrize("state", ["unclear", "none_stated", "unread"])
async def test_years_that_are_not_decided_leave_nothing_out(
    database: Database, person: UUID, board_id: UUID, state: str
) -> None:
    await wants(database, person, "Gardener")
    await worked_since(database, person, 2025, 1)
    await add_job(database, board_id, "Gardener", replace(naming("Plain."), experience=state))

    page = await listed(database, person)

    assert (page.total, page.left_out_for_years) == (1, 0)


@pytest.mark.parametrize("undated", [False, True])
async def test_an_uncertain_time_leaves_nothing_out(
    database: Database, person: UUID, board_id: UUID, undated: bool
) -> None:
    await wants(database, person, "Gardener")
    if undated:
        await worked_since(database, person, 2025, 1)
        await save_user_fact(person, WorkedJob(title="Picker"), database=database)
    await add_job(database, board_id, "Gardener", replace(naming("Plain."), asks_years=15))

    page = await listed(database, person)

    assert (page.total, page.left_out_for_years) == (1, 0)
    assert [short_of_years(shown) for shown in page.jobs] == [False]


async def test_only_open_undecided_jobs_here_of_wanted_companies_are_listed_and_counted(
    database: Database, settings: Settings, person: UUID, board_id: UUID
) -> None:
    await wants(database, person, "Gardener", "Example Forge")
    await worked_since(database, person, 2024, 3)
    await has_skills(database, person, "wound care", "motor controls")
    both = "wound care, motor controls"
    forge = await add_board(database, "forge", "Example Forge")
    await add_job(database, board_id, "Kept", naming(both))
    await add_job(database, board_id, "Closed", replace(naming(both), closed=True))
    await add_job(database, board_id, "Elsewhere", replace(naming(both), markets=("india",)))
    await add_job(database, forge, "Avoided", naming(both))
    await add_job(database, board_id, "Too many years", replace(naming(both), asks_years=9))
    await add_job(
        database, board_id, "Elsewhere and years", replace(naming(both), markets=(), asks_years=9)
    )
    skipped = await add_job(database, board_id, "Skipped", replace(naming(both), asks_years=9))
    await run_due(database, settings)
    await decide(database, person, skipped, "skip")

    page = await listed(database, person)

    assert (titles(page), page.total, page.left_out_for_years) == (["Kept"], 1, 1)


async def test_without_roles_the_skills_alone_decide(
    database: Database, settings: Settings, person: UUID, board_id: UUID
) -> None:
    await has_skills(database, person, "wound care", "motor controls")
    await add_job(database, board_id, "By skills", naming("wound care, motor controls"))
    await add_job(database, board_id, "Other", naming("Plain."))
    await run_due(database, settings)

    page = await listed(database, person)

    assert (titles(page), page.view, page.preferences_saved) == (["By skills"], "matching", False)


async def test_without_skills_the_list_holds_the_roles_newest_first(
    database: Database, person: UUID, board_id: UUID
) -> None:
    await wants(database, person, "Gardener")
    await add_job(database, board_id, "Gardener", naming("wound care", age=9))
    await add_job(database, board_id, "Gardener", naming("wound care", age=2))
    await add_job(database, board_id, "Other", naming("wound care"))

    page = await listed(database, person)

    assert [shown.job.published_at for shown in page.jobs] == [days_before(2), days_before(9)]
    assert (page.by_skills, page.skill_search) == (False, "up_to_date")


async def test_one_skill_alone_adds_no_job(
    database: Database, settings: Settings, person: UUID, board_id: UUID
) -> None:
    await has_skills(database, person, "wound care")
    await add_job(database, board_id, "Ward Sister", naming("wound care"))
    await run_due(database, settings)

    page = await listed(database, person)

    assert (page.jobs, page.total, page.view, page.by_skills) == ((), 0, "matching", True)


async def test_a_removed_skill_stops_counting_before_the_next_matching(
    database: Database, settings: Settings, person: UUID, board_id: UUID
) -> None:
    ids = await has_skills(database, person, "wound care", "motor controls")
    await add_job(database, board_id, "By skills", naming("wound care, motor controls"))
    await run_due(database, settings)

    await remove_fact(person, ids[0], database=database)

    assert (await listed(database, person)).jobs == ()


async def search_state(database: Database, account_id: UUID) -> SkillSearchState:
    return (await listed(database, account_id)).skill_search


async def refresh_postings(database: Database) -> None:
    async with database.unit_of_work() as session:
        await skill_matches.mark_postings_changed(session, 0)


async def give_up_matching(database: Database, account_id: UUID) -> None:
    async with database.unit_of_work() as session:
        claim = await skill_matches.claim_skill_matching(session, account_id, 60)
    assert claim is not None
    async with database.unit_of_work() as session:
        await skill_matches.record_skill_matching_failure(session, claim)


async def test_skills_added_after_a_matching_without_any_are_being_looked_up(
    database: Database, settings: Settings, person: UUID, board_id: UUID
) -> None:
    await add_job(database, board_id, "By skills", naming("wound care, motor controls"))
    await run_due(database, settings)
    await wants(database, person, "Gardener")

    await has_skills(database, person, "wound care", "motor controls")

    waiting = await listed(database, person)
    assert (waiting.total, waiting.skill_search) == (0, "looking_up")
    await run_due(database, settings)
    found = await listed(database, person)
    assert (titles(found), found.skill_search) == (["By skills"], "up_to_date")


async def test_only_a_skill_that_is_new_to_the_matching_is_being_looked_up(
    database: Database, settings: Settings, person: UUID, board_id: UUID
) -> None:
    first, second = await has_skills(database, person, "wound care", "motor controls")
    assert await search_state(database, person) == "looking_up"
    await run_due(database, settings)
    assert await search_state(database, person) == "up_to_date"

    await has_skills(database, person, "conduit bending")
    assert await search_state(database, person) == "looking_up"
    await run_due(database, settings)

    await confirm_fact(person, first, correction=Skill(name="general ledger"), database=database)
    assert await search_state(database, person) == "looking_up"
    await run_due(database, settings)

    await remove_fact(person, second, database=database)
    assert await search_state(database, person) == "up_to_date"


async def test_a_refresh_of_the_postings_alone_is_no_search_that_is_waited_for(
    database: Database, settings: Settings, person: UUID, board_id: UUID
) -> None:
    await has_skills(database, person, "wound care", "motor controls")
    await run_due(database, settings)

    await refresh_postings(database)

    assert await search_state(database, person) == "up_to_date"


async def test_a_search_that_was_given_up_is_said_to_have_failed(
    database: Database, settings: Settings, person: UUID, board_id: UUID
) -> None:
    await add_job(database, board_id, "By skills", naming("wound care, motor controls"))
    await has_skills(database, person, "wound care", "motor controls")
    await give_up_matching(database, person)
    assert await search_state(database, person) == "failed"

    await refresh_postings(database)
    assert await search_state(database, person) == "looking_up"
    await run_due(database, settings)
    assert await search_state(database, person) == "up_to_date"

    await refresh_postings(database)
    await give_up_matching(database, person)
    stale = await listed(database, person)
    assert (titles(stale), stale.skill_search) == (["By skills"], "failed")

    await refresh_postings(database)
    assert await search_state(database, person) == "failed"
    await has_skills(database, person, "conduit bending")
    assert await search_state(database, person) == "looking_up"
    async with database.unit_of_work() as session:
        await skill_matches.claim_skill_matching(session, person, 60)
    assert await search_state(database, person) == "looking_up"


async def test_the_jobs_of_an_account_being_deleted_are_read_without_waiting(
    database: Database, person: UUID, board_id: UUID
) -> None:
    async with database.unit_of_work() as session:
        await session.execute(delete(AccountRecord).where(AccountRecord.id == person))
        async with asyncio.timeout(10):
            assert (await listed(database, person)).jobs == ()


async def test_a_skill_beyond_the_searches_allowed_is_not_waited_for_for_ever(
    database: Database, settings: Settings, person: UUID, board_id: UUID
) -> None:
    one_search = settings.model_copy(update={"skill_match_max_searches": 1})
    await has_skills(database, person, "wound care", "motor controls")
    await run_due(database, one_search)

    await refresh_postings(database)
    assert await search_state(database, person) == "up_to_date"

    await has_skills(database, person, "conduit bending")
    assert await search_state(database, person) == "looking_up"


async def test_many_skills_outrank_a_fitting_title_and_a_few_do_not(
    database: Database, settings: Settings, person: UUID, board_id: UUID
) -> None:
    skills = (
        "wound care",
        "motor controls",
        "conduit bending",
        "general ledger",
        "medication administration",
        "food safety",
        "soil testing",
        "irrigation design",
        "pest control",
        "plant propagation",
        "greenhouse management",
        "compost management",
    )
    await wants(database, person, "Gardener")
    await has_skills(database, person, *skills)
    for title, count, age in [
        ("Five", 5, 1),
        ("Seven", 7, 1),
        ("Ten", 10, 1),
        ("Twelve", 12, 5),
    ]:
        await add_job(database, board_id, title, naming(", ".join(skills[:count]), age=age))
    await add_job(database, board_id, "Gardener", naming("Plain.", age=1))
    await run_due(database, settings)

    page = await listed(database, person)

    assert titles(page) == ["Ten", "Twelve", "Seven", "Gardener", "Five"]


async def test_a_cursor_made_under_other_weights_leads_on_through_the_list(
    database: Database,
    settings: Settings,
    person: UUID,
    board_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(open_jobs, "OPEN_JOBS_PAGE_SIZE", 1)
    names = (
        "wound care",
        "motor controls",
        "conduit bending",
        "general ledger",
        "food safety",
        "soil testing",
        "irrigation design",
    )
    await wants(database, person, "Gardener")
    await has_skills(database, person, *names)
    await add_job(database, board_id, "Gardener", naming("Plain.", age=1))
    await add_job(database, board_id, "Older gardener", naming("Plain.", age=30))
    await add_job(database, board_id, "Seven skills", naming(", ".join(names), age=1))
    await run_due(database, settings)
    with monkeypatch.context() as earlier:
        earlier.setattr(job_fit, "SKILL_COUNTS_AS_NEWER_BY", timedelta(days=1))
        cursor = (await listed(database, person)).next_cursor

    second = await listed(database, person, cursor=cursor)

    assert (titles(second), second.total) == (["Older gardener"], 3)
    assert titles(await listed(database, person)) == ["Seven skills"]


async def test_another_accounts_match_of_the_same_posting_stays_its_own(
    database: Database, settings: Settings, person: UUID, board_id: UUID
) -> None:
    other = await add_account(database, "other@example.com")
    await choose(database, other, "us")
    await wants(database, person, "Gardener")
    await has_skills(database, person, "conduit bending", "general ledger")
    await has_skills(database, other, "wound care", "motor controls")
    every = "conduit bending, general ledger, wound care, motor controls"
    await add_job(database, board_id, "Gardener", naming(every))
    await run_due(database, settings)

    own = await listed(database, person)
    others = await listed(database, other)

    assert [set(shown.fit.skills) for shown in own.jobs] == [{"conduit bending", "general ledger"}]
    assert [set(shown.fit.skills) for shown in others.jobs] == [{"wound care", "motor controls"}]


async def test_one_written_skill_named_in_two_ways_by_a_posting_counts_once(
    database: Database, settings: Settings, person: UUID, board_id: UUID
) -> None:
    await has_skills(database, person, "Programming (Python, Kotlin)")
    await add_job(database, board_id, "Code", naming("Python, Kotlin and wound care."))
    await run_due(database, settings)
    assert (await listed(database, person)).jobs == ()

    await has_skills(database, person, "wound care")
    await run_due(database, settings)

    assert titles(await listed(database, person)) == ["Code"]


async def test_a_removed_skill_is_no_longer_among_those_a_job_names(
    database: Database, settings: Settings, person: UUID, board_id: UUID
) -> None:
    removed, *_ = await has_skills(
        database, person, "wound care", "motor controls", "conduit bending"
    )
    await add_job(
        database, board_id, "By skills", naming("wound care, motor controls, conduit bending")
    )
    await run_due(database, settings)

    await remove_fact(person, removed, database=database)

    page = await listed(database, person)
    assert [set(shown.fit.skills) for shown in page.jobs] == [{"motor controls", "conduit bending"}]


async def test_the_skills_of_another_account_list_nothing(
    database: Database, settings: Settings, person: UUID, board_id: UUID
) -> None:
    other = await add_account(database, "other@example.com")
    await choose(database, other, "us")
    await has_skills(database, other, "wound care", "motor controls")
    await wants(database, person, "Gardener")
    await has_skills(database, person, "conduit bending", "general ledger")
    await add_job(database, board_id, "By their skills", naming("wound care, motor controls"))
    await run_due(database, settings)

    assert (await listed(database, person)).jobs == ()
    assert titles(await listed(database, other)) == ["By their skills"]


async def test_a_matching_between_two_pages_raises_nothing(
    database: Database,
    settings: Settings,
    person: UUID,
    board_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(open_jobs, "OPEN_JOBS_PAGE_SIZE", 1)
    await has_skills(database, person, "wound care", "motor controls")
    both = "wound care, motor controls"
    await add_job(database, board_id, "First", naming(both, age=1))
    await add_job(database, board_id, "Second", naming(both, age=2))
    await run_due(database, settings)
    first = await listed(database, person)

    await has_skills(database, person, "conduit bending")
    await add_job(database, board_id, "Third", naming("wound care, conduit bending", age=3))
    await run_due(database, settings)

    second = await listed(database, person, cursor=first.next_cursor)
    assert (titles(first), titles(second)) == (["First"], ["Second"])


async def test_a_cursor_of_one_list_is_refused_by_the_other(
    database: Database, person: UUID, board_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(open_jobs, "OPEN_JOBS_PAGE_SIZE", 1)
    await wants(database, person, "Gardener")
    await add_job(database, board_id, "Gardener", naming("Plain.", age=1))
    await add_job(database, board_id, "Gardener", naming("Plain.", age=2))

    fitting = (await listed(database, person)).next_cursor
    every = (await listed(database, person, "all")).next_cursor

    with pytest.raises(InvalidCursorError):
        await listed(database, person, "all", cursor=fitting)
    with pytest.raises(InvalidCursorError):
        await listed(database, person, cursor=every)


async def test_of_the_copies_of_a_job_the_best_fit_within_reach_is_listed(
    database: Database, settings: Settings, person: UUID, board_id: UUID
) -> None:
    await has_skills(database, person, "Kubernetes", "Terraform")
    await wants(database, person, "Gardener")
    await worked_since(database, person, 2023)
    one, two = uuid4(), uuid4()
    skilled = "Kubernetes and Terraform."
    await add_job(database, board_id, "Gardener", Job(same_job=one, published=days_before(1)))
    best = await add_job(
        database,
        board_id,
        "Gardener",
        Job(same_job=one, published=days_before(2), description=skilled, places=("Pune",)),
    )
    await add_job(
        database, board_id, "Gardener", Job(same_job=one, published=days_before(1), asks_years=20)
    )
    for place in ("Rome", "Oslo"):
        await add_job(
            database, board_id, "Gardener", Job(same_job=two, places=(place,), asks_years=20)
        )
    await run_due(database, settings)

    page = await listed(database, person)

    assert [shown.job.id for shown in page.jobs] == [best]
    assert (page.total, page.left_out_for_years) == (1, 1)


async def test_the_reasons_are_the_same_on_every_view_and_after_a_choice(
    database: Database, settings: Settings, person: UUID, board_id: UUID
) -> None:
    await wants(database, person, "Gardener")
    await has_skills(database, person, "wound care")
    await worked_since(database, person, 2024, 4)
    job = replace(naming("You know wound care."), asks_years=2.5)
    job_id = await add_job(database, board_id, "Head Gardener", job)
    await run_due(database, settings)

    [matching] = (await listed(database, person)).jobs
    every = {shown.job.id: shown.fit for shown in (await listed(database, person, "all")).jobs}
    await decide(database, person, job_id, "apply")
    chosen = await read_job(person, job_id, today=TODAY, database=database)

    assert matching.fit == JobFit(
        role="Gardener",
        skills=("wound care",),
        years=YearsAsked(
            minimum_years=2.5,
            evidence="Years asked.",
            comparison="short",
            months_worked=24,
            worked_exactly=True,
        ),
    )
    assert every[job_id] == chosen.fit == matching.fit


async def test_the_first_role_that_the_title_fits_is_named(
    database: Database, person: UUID, board_id: UUID
) -> None:
    preferences = JobPreferences(
        roles=("Cook", "Gardener", "Head Gardener"),
        workplaces=frozenset({"onsite"}),
        open_to_relocation=False,
    )
    await save_job_preferences(person, preferences, database=database)
    await add_job(database, board_id, "Head Gardener", naming("Plain."))

    [shown] = (await listed(database, person)).jobs

    assert shown.fit == JobFit(role="Gardener")


async def test_years_that_are_not_clear_are_said_to_be(
    database: Database, person: UUID, board_id: UUID
) -> None:
    await wants(database, person, "Gardener")
    for age, state in enumerate(("unclear", "none_stated", "unread")):
        job = replace(naming("Plain.", age=age), experience=state)
        await add_job(database, board_id, "Gardener", job)

    page = await listed(database, person)

    assert [shown.fit.years_unclear for shown in page.jobs] == [True, False, False]
