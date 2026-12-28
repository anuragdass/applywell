from datetime import datetime, timedelta
from uuid import UUID

import httpx2
import pytest
from pydantic import JsonValue

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.schemas.job_boards import JobBoardAddress, RefreshSummary
from applywell.schemas.jobs import URL_MAX_LENGTH
from applywell.schemas.open_jobs import OpenJobsPage
from applywell.schemas.profile import Markets
from applywell.services import open_jobs
from applywell.services.job_decisions import decide_on_job
from applywell.services.open_jobs import read_open_jobs
from applywell.services.profile import save_user_fact
from tests.conftest import database_time, eventually
from tests.job_feeds import greenhouse_job
from tests.services.test_job_boards import add, feed, refresh, stored_postings
from tests.services.test_open_jobs import TODAY, statements_of

JOB_URL = "https://jobs.example.com/"
ASHBY = JobBoardAddress(platform="ashby", name="example-orchard")


@pytest.fixture
async def american(database: Database, account_id: UUID) -> UUID:
    await save_user_fact(account_id, Markets(markets=frozenset({"us"})), database=database)
    return account_id


def url_stored_at(length: int) -> str:
    # Each accented letter is stored as six characters.
    letters, rest = divmod(length - len(JOB_URL), 6)
    return JOB_URL + "é" * letters + "a" * rest


async def test_an_address_is_accepted_up_to_the_length_it_is_stored_at(
    database: Database, settings: Settings, american: UUID
) -> None:
    board_id = await add(database)
    place: JsonValue = {"name": "Austin, TX"}
    longest, too_long = url_stored_at(URL_MAX_LENGTH), url_stored_at(URL_MAX_LENGTH + 1)

    summary = await refresh(
        database,
        settings,
        board_id,
        feed(
            greenhouse_job(1, location=place, absolute_url=longest),
            greenhouse_job(2, location=place, absolute_url=too_long),
        ),
    )

    assert len(too_long) < URL_MAX_LENGTH
    assert summary == RefreshSummary(new=1, rejected=1)
    assert [len(posting.url) for posting in (await stored_postings(database)).values()] == [
        URL_MAX_LENGTH
    ]
    page = await read_open_jobs(american, today=TODAY, database=database)
    assert [len(str(shown.job.url)) for shown in page.jobs] == [URL_MAX_LENGTH]


def ashby_jobs(**published: datetime) -> httpx2.Response:
    jobs = [
        {
            "id": name,
            "title": name,
            "jobUrl": JOB_URL + name,
            "location": "Austin, TX",
            "isListed": True,
            "publishedAt": moment.isoformat(),
        }
        for name, moment in published.items()
    ]
    return httpx2.Response(200, json={"jobs": jobs})


async def publish(
    database: Database, settings: Settings, board_id: UUID, **published: datetime
) -> None:
    await refresh(database, settings, board_id, lambda request: ashby_jobs(**published))


def shown(page: OpenJobsPage) -> list[tuple[str, datetime | None]]:
    return [(shown.job.title, shown.job.published_at) for shown in page.jobs]


@pytest.fixture
def pages_of_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(open_jobs, "OPEN_JOBS_PAGE_SIZE", 1)


@pytest.mark.usefixtures("pages_of_one")
async def test_a_job_published_again_moves_up_with_its_new_date_and_never_repeats(
    database: Database, settings: Settings, american: UUID
) -> None:
    board_id = await add(database, ASHBY)
    start = await database_time(database)
    long_ago, lately, between = (start - timedelta(days=days) for days in (40, 5, 10))
    await publish(database, settings, board_id, a=long_ago, b=lately, c=between)
    first = await read_open_jobs(american, today=TODAY, database=database)
    assert shown(first) == [("b", lately)]

    again = await database_time(database)
    later_still = await database_time(database)
    await publish(database, settings, board_id, a=again, b=later_still, c=between)

    second = await read_open_jobs(
        american, cursor=first.next_cursor, today=TODAY, database=database
    )
    assert (shown(second), second.next_cursor) == ([("c", between)], None)
    top = await read_open_jobs(american, today=TODAY, database=database)
    assert shown(top) == [("b", later_still)]
    next_one = await read_open_jobs(
        american, cursor=top.next_cursor, today=TODAY, database=database
    )
    assert shown(next_one) == [("a", again)]


@pytest.mark.usefixtures("pages_of_one")
async def test_a_future_moment_is_believed_only_after_a_refresh_that_follows_it(
    database: Database, settings: Settings, american: UUID
) -> None:
    board_id = await add(database, ASHBY)
    start = await database_time(database)
    soon, yesterday = start + timedelta(seconds=1), start - timedelta(days=1)
    await publish(database, settings, board_id, a=soon, b=yesterday)
    first = await read_open_jobs(american, today=TODAY, database=database)
    assert shown(first) == [("a", None)]

    async def passed() -> bool:
        return await database_time(database) > soon

    await eventually(passed)
    unchanged = await read_open_jobs(american, today=TODAY, database=database)
    assert unchanged.model_copy(update={"moment": first.moment}) == first
    await publish(database, settings, board_id, a=soon, b=yesterday)

    second = await read_open_jobs(
        american, cursor=first.next_cursor, today=TODAY, database=database
    )
    assert (shown(second), second.next_cursor) == ([("b", yesterday)], None)
    assert shown(await read_open_jobs(american, today=TODAY, database=database)) == [("a", soon)]


async def test_the_import_leaves_the_listed_moment_to_the_database(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database)

    with statements_of(database) as statements:
        await refresh(database, settings, board_id, feed(greenhouse_job(1)))
        await refresh(database, settings, board_id, feed(greenhouse_job(1, title="Grower")))

    writes = [
        statement
        for statement in statements
        if statement.startswith(("INSERT INTO job_postings", "UPDATE job_postings"))
    ]
    assert writes
    assert not any("listed_at" in statement for statement in writes)
    [posting] = (await stored_postings(database)).values()
    assert posting.listed_at == posting.source_published_at


async def test_an_apply_is_asked_again_after_a_job_returns_and_a_skip_is_not(
    database: Database, settings: Settings, american: UUID
) -> None:
    board_id = await add(database)
    place: JsonValue = {"name": "Austin, TX"}
    wanted, unwanted = (greenhouse_job(number, location=place) for number in (1, 2))
    await refresh(database, settings, board_id, feed(wanted, unwanted))
    stored = await stored_postings(database)
    wanted_id, unwanted_id = stored["1"].id, stored["2"].id
    await decide_on_job(american, wanted_id, "apply", database=database)
    await decide_on_job(american, unwanted_id, "skip", database=database)

    await refresh(database, settings, board_id, feed())
    await refresh(database, settings, board_id, feed(wanted, unwanted))

    page = await read_open_jobs(american, today=TODAY, database=database)
    assert ([shown.job.id for shown in page.jobs], page.total) == ([wanted_id], 1)

    assert await decide_on_job(american, wanted_id, "apply", database=database) == "will_apply"
    for _ in range(2):
        await refresh(database, settings, board_id, feed(wanted, unwanted))
        page = await read_open_jobs(american, today=TODAY, database=database)
        assert (page.jobs, page.total) == ((), 0)
