from uuid import UUID, uuid4, uuid7

import pytest
from sqlalchemy import select

from applywell.config import Settings
from applywell.db.accounts import AccountNotFoundError
from applywell.db.connection import Database
from applywell.db.models import EventRecord
from applywell.schemas.open_jobs import ListNews, NewsView, OpenJobsPage
from applywell.services.open_jobs import NoMarketsChosenError, read_list_news
from tests.conftest import add_account
from tests.services.test_fitting_jobs import (
    board_id,
    give_up_matching,
    has_skills,
    listed,
    person,
    refresh_postings,
    wants,
    worked_since,
)
from tests.services.test_open_jobs import TODAY, Job, add_job, choose, decide
from tests.services.test_skill_matching import run_due

__all__ = ["board_id", "person"]

BY_SKILLS = "wound care, motor controls"


async def news(
    database: Database, account_id: UUID, page: OpenJobsPage, view: NewsView = "matching"
) -> ListNews:
    return await read_list_news(
        account_id, view=view, since=page.moment, today=TODAY, database=database
    )


async def new_jobs(database: Database, account_id: UUID, page: OpenJobsPage) -> int:
    return (await news(database, account_id, page)).new_jobs


def new(description: str = "Nothing more.", same_job: UUID | None = None) -> Job:
    return Job(description=description, job_id=uuid7(), same_job=same_job)


async def test_a_job_with_a_fitting_title_is_new_once_it_is_stored(
    database: Database, person: UUID, board_id: UUID
) -> None:
    await wants(database, person, "Gardener")
    await add_job(database, board_id, "Gardener", new())
    page = await listed(database, person)
    assert await news(database, person, page) == ListNews(
        new_jobs=0, skill_search="up_to_date", profile_version=page.profile_version
    )

    await add_job(database, board_id, "Head Gardener", new())
    await add_job(database, board_id, "Baker", new())

    assert await new_jobs(database, person, page) == 1
    assert await new_jobs(database, person, await listed(database, person)) == 0


async def test_a_job_that_fits_by_skills_is_new_once_the_search_has_found_it(
    database: Database, settings: Settings, person: UUID, board_id: UUID
) -> None:
    await has_skills(database, person, "wound care", "motor controls")
    await add_job(database, board_id, "Known", new(BY_SKILLS))
    await run_due(database, settings)
    await add_job(database, board_id, "Stored before the page was opened", new(BY_SKILLS))
    page = await listed(database, person)
    assert await new_jobs(database, person, page) == 0

    await refresh_postings(database)
    await run_due(database, settings)

    assert await new_jobs(database, person, page) == 1
    assert await new_jobs(database, person, await listed(database, person)) == 0


async def test_the_end_of_a_first_search_is_news(
    database: Database, settings: Settings, person: UUID, board_id: UUID
) -> None:
    await has_skills(database, person, "wound care", "motor controls")
    await add_job(database, board_id, "By skills", new(BY_SKILLS))
    page = await listed(database, person)
    assert (page.skill_search, page.moment.matched_at) == ("looking_up", None)

    await run_due(database, settings)

    assert await news(database, person, page) == ListNews(
        new_jobs=1, skill_search="up_to_date", profile_version=page.profile_version
    )


async def test_a_search_that_was_given_up_is_news(
    database: Database, person: UUID, board_id: UUID
) -> None:
    await has_skills(database, person, "wound care")
    page = await listed(database, person)

    await give_up_matching(database, person)

    assert await news(database, person, page) == ListNews(
        new_jobs=0, skill_search="failed", profile_version=page.profile_version
    )


async def test_only_what_the_list_would_show_counts_as_new(
    database: Database, person: UUID, board_id: UUID
) -> None:
    await wants(database, person, "Gardener")
    await worked_since(database, person, TODAY.year)
    known = uuid4()
    await add_job(database, board_id, "Gardener", new(same_job=known))
    page = await listed(database, person)

    await add_job(database, board_id, "Gardener", new(same_job=known))
    await add_job(
        database, board_id, "Gardener", Job(job_id=uuid7(), asks_years=20, experience="decided")
    )
    await add_job(database, board_id, "Gardener", Job(job_id=uuid7(), closed=True))
    await add_job(database, board_id, "Gardener", Job(job_id=uuid7(), markets=("india",)))
    skipped = await add_job(database, board_id, "Gardener", new())
    await decide(database, person, skipped, "skip")
    assert await new_jobs(database, person, page) == 0

    twice = uuid4()
    await add_job(database, board_id, "Gardener", new(same_job=twice))
    await add_job(database, board_id, "Gardener", new(same_job=twice))
    assert await new_jobs(database, person, page) == 1


async def test_every_open_job_counts_on_the_list_of_all(
    database: Database, person: UUID, board_id: UUID
) -> None:
    await wants(database, person, "Gardener")
    page = await listed(database, person, "all")

    await add_job(database, board_id, "Baker", new())

    assert (await news(database, person, page, "all")).new_jobs == 1
    assert (await news(database, person, page)).new_jobs == 0


async def test_a_person_without_roles_or_skills_hears_of_every_job(
    database: Database, person: UUID, board_id: UUID
) -> None:
    page = await listed(database, person)

    await add_job(database, board_id, "Baker", new())

    assert await new_jobs(database, person, page) == 1


async def test_the_end_of_each_search_is_told_to_its_account(
    database: Database, settings: Settings, person: UUID
) -> None:
    other = await add_account(database, "other@example.com")
    await run_due(database, settings)
    await refresh_postings(database)
    await give_up_matching(database, person)

    async with database.unit_of_work() as session:
        rows = await session.execute(
            select(EventRecord.account_id, EventRecord.kind)
            .where(EventRecord.kind == "jobs_changed")
            .order_by(EventRecord.id)
        )
        told = [account_id for account_id, _ in rows]
    assert sorted(told[:-1]) == sorted((person, other))
    assert told[-1] == person


async def test_nobody_and_a_person_without_countries_hear_nothing(
    database: Database, person: UUID
) -> None:
    page = await listed(database, person)
    homeless = await add_account(database, "other@example.com")

    with pytest.raises(NoMarketsChosenError):
        await news(database, homeless, page)
    with pytest.raises(AccountNotFoundError):
        await news(database, uuid4(), page)
    await choose(database, homeless, "us")
    assert await new_jobs(database, homeless, page) == 0
