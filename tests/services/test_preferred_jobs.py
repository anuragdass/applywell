"""Jobs that match, set against the level, workplace and cities a person prefers."""

from uuid import UUID

import pytest

from applywell.db.connection import Database
from applywell.schemas.job_traits import LevelMismatch, PreferenceMismatch, WorkplaceMismatch
from applywell.schemas.open_jobs import OpenJobsPage
from applywell.schemas.profile import JobPreferences
from applywell.services.open_jobs import read_best_jobs, read_job, read_open_jobs
from applywell.services.profile import save_job_preferences
from tests.services.job_traits.preferring import preferring
from tests.services.test_open_jobs import TODAY, Job, add_board, add_job, choose, titles


@pytest.fixture
async def board_id(database: Database) -> UUID:
    return await add_board(database, "example-orchard", "Example Orchard")


@pytest.fixture
async def person(database: Database, account_id: UUID) -> UUID:
    await choose(database, account_id, "us")
    return account_id


async def prefers(database: Database, account_id: UUID, preferences: JobPreferences) -> None:
    await save_job_preferences(account_id, preferences, database=database)


async def both_lists(database: Database, account_id: UUID) -> tuple[OpenJobsPage, OpenJobsPage]:
    matching = await read_open_jobs(account_id, today=TODAY, database=database)
    unfit = await read_open_jobs(account_id, view="unfit", today=TODAY, database=database)
    assert matching.left_out == unfit.total == unfit.left_out
    return matching, unfit


async def test_only_another_stated_level_leaves_a_job_out(
    database: Database, person: UUID, board_id: UUID
) -> None:
    await prefers(database, person, preferring(levels=("mid", "senior")))
    await add_job(database, board_id, "Gardener")
    await add_job(database, board_id, "Gardener senior or lead", Job(levels=("senior", "lead")))
    await add_job(database, board_id, "Gardener lead", Job(levels=("lead",)))

    matching, unfit = await both_lists(database, person)

    assert set(titles(matching)) == {"Gardener", "Gardener senior or lead"}
    assert titles(unfit) == ["Gardener lead"]
    assert unfit.jobs[0].fit.mismatch == PreferenceMismatch(
        level=LevelMismatch(stated=("lead",), accepted=("mid", "senior"))
    )
    assert all(shown.fit.mismatch == PreferenceMismatch() for shown in matching.jobs)


async def test_only_another_stated_workplace_leaves_a_job_out(
    database: Database, person: UUID, board_id: UUID
) -> None:
    await prefers(database, person, preferring(workplaces=("remote",)))
    await add_job(database, board_id, "Gardener")
    await add_job(database, board_id, "Gardener anywhere", Job(workplaces=("remote", "hybrid")))
    await add_job(database, board_id, "Gardener on site", Job(workplaces=("onsite",)))

    matching, unfit = await both_lists(database, person)

    assert set(titles(matching)) == {"Gardener", "Gardener anywhere"}
    assert titles(unfit) == ["Gardener on site"]
    assert unfit.jobs[0].fit.mismatch == PreferenceMismatch(
        workplace=WorkplaceMismatch(stated=("onsite",), accepted=("remote",))
    )


async def test_only_a_job_wholly_in_other_cities_is_left_out(
    database: Database, person: UUID, board_id: UUID
) -> None:
    await prefers(database, person, preferring(cities=("Palo Alto",)))
    bay = "San Francisco Bay Area"
    await add_job(database, board_id, "Gardener")
    await add_job(database, board_id, "Gardener in two", Job(cities=(bay, "Boston")))
    await add_job(
        database, board_id, "Gardener remote", Job(cities=("Boston",), workplaces=("remote",))
    )
    await add_job(database, board_id, "Gardener in Boston", Job(cities=("Boston",)))

    matching, unfit = await both_lists(database, person)

    assert set(titles(matching)) == {"Gardener", "Gardener in two", "Gardener remote"}
    assert titles(unfit) == ["Gardener in Boston"]
    assert unfit.jobs[0].fit.mismatch == PreferenceMismatch(in_another_city=True)


async def test_a_remote_job_elsewhere_is_left_out_when_remote_is_not_wanted(
    database: Database, person: UUID, board_id: UUID
) -> None:
    await prefers(database, person, preferring(workplaces=("hybrid",), cities=("Austin",)))
    job = Job(cities=("Boston",), workplaces=("remote", "hybrid"))
    await add_job(database, board_id, "Gardener", job)

    _, unfit = await both_lists(database, person)

    assert unfit.jobs[0].fit.mismatch == PreferenceMismatch(in_another_city=True)


async def test_a_mover_loses_no_job_for_its_place(
    database: Database, person: UUID, board_id: UUID
) -> None:
    await prefers(database, person, preferring(cities=("Austin",), moves=True))
    await add_job(database, board_id, "Gardener", Job(cities=("Boston",)))

    matching, unfit = await both_lists(database, person)

    assert (titles(matching), titles(unfit)) == (["Gardener"], [])
    assert matching.unknown_cities == ()


async def test_an_unknown_city_is_named_and_leaves_no_job_out_for_its_place(
    database: Database, person: UUID, board_id: UUID
) -> None:
    await prefers(database, person, preferring(cities=("Austin", "Zzyzx")))
    await add_job(database, board_id, "Gardener", Job(cities=("Boston",)))

    matching, unfit = await both_lists(database, person)

    assert (titles(matching), titles(unfit)) == (["Gardener"], [])
    assert matching.unknown_cities == ("Zzyzx",)


async def test_a_job_stays_when_a_copy_of_it_is_in_a_named_city(
    database: Database, person: UUID, board_id: UUID
) -> None:
    await prefers(database, person, preferring(cities=("Austin",)))
    job = await add_job(database, board_id, "Gardener", Job(same_job=board_id, cities=("Austin",)))
    await add_job(database, board_id, "Gardener", Job(same_job=board_id, cities=("Boston",)))

    matching, unfit = await both_lists(database, person)

    assert [shown.job.id for shown in matching.jobs] == [job]
    assert unfit.total == 0


async def test_a_job_left_out_is_not_among_the_best_but_says_why_on_its_page_and_in_all_jobs(
    database: Database, person: UUID, board_id: UUID
) -> None:
    await prefers(database, person, preferring(levels=("mid",)))
    job_id = await add_job(database, board_id, "Gardener lead", Job(levels=("lead",)))

    best = await read_best_jobs(person, today=TODAY, limit=5, database=database)
    job = await read_job(person, job_id, today=TODAY, database=database)
    every = await read_open_jobs(person, view="all", today=TODAY, database=database)

    assert best == ()
    assert job.fit.mismatch.level is not None
    assert [shown.fit.mismatch for shown in every.jobs] == [job.fit.mismatch]
