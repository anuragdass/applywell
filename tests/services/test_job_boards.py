import asyncio
import threading
from collections.abc import AsyncGenerator, Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid7

import httpx2
import pytest
from pydantic import JsonValue
from sqlalchemy import exc, select, text
from sqlalchemy.orm import undefer

from applywell.clients.job_feed import (
    BoardNameInvalidError,
    BoardNotFoundError,
    BoardUnavailableError,
    FeedResponseInvalidError,
    JobFeedError,
)
from applywell.config import Settings
from applywell.db.connection import DATABASE_UNAVAILABLE, Database
from applywell.db.job_postings import (
    JobBoardExistsError,
    JobBoardNotFoundError,
    add_job_board,
)
from applywell.db.models import JobBoardRecord, JobPostingRecord
from applywell.schemas.experience import ExperienceAsked
from applywell.schemas.job_boards import JobBoard, JobBoardAddress, RefreshSummary
from applywell.schemas.job_places import JobPlaces
from applywell.services import job_boards, listing_reading
from applywell.services.experience_asked import read_experience_asked
from applywell.services.job_board_links import UnsupportedSiteError
from applywell.services.job_boards import (
    add_job_board_from_link,
    add_starter_boards,
    refresh_job_board,
)
from applywell.services.job_places import read_job_places
from applywell.services.starter_companies import starter_companies
from tests.conftest import eventually
from tests.job_feeds import greenhouse_job

type Respond = Callable[[httpx2.Request], httpx2.Response]
type Handler = Respond | Callable[[httpx2.Request], Coroutine[None, None, httpx2.Response]]

SAVER_NAME = "applywell-saver"
ORCHARD = JobBoardAddress(platform="greenhouse", name="example-orchard")


def feed(*jobs: JsonValue) -> Respond:
    return lambda request: httpx2.Response(200, json={"jobs": list(jobs)})


def answer(status: int, **headers: str) -> Respond:
    return lambda request: httpx2.Response(status, headers=headers, content=b"not a job list")


async def add(database: Database, address: JobBoardAddress = ORCHARD) -> UUID:
    async with database.unit_of_work() as session:
        return (await add_job_board(session, address)).id


async def refresh(
    database: Database, settings: Settings, board_id: UUID, handler: Handler
) -> RefreshSummary:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        return await refresh_job_board(board_id, database=database, http=http, settings=settings)


async def stored_board(database: Database, board_id: UUID) -> JobBoardRecord:
    async with database.unit_of_work() as session:
        return await session.get_one(JobBoardRecord, board_id)


async def stored_postings(database: Database) -> dict[str, JobPostingRecord]:
    async with database.unit_of_work() as session:
        whole = select(JobPostingRecord).options(undefer(JobPostingRecord.search_vector))
        records = await session.scalars(whole)
        return {record.external_id: record for record in records}


async def open_ids(database: Database) -> set[str]:
    postings = await stored_postings(database)
    return {key for key, posting in postings.items() if posting.closed_at is None}


def stored_fields(posting: JobPostingRecord) -> dict[str, object]:
    return {
        column.key: getattr(posting, column.key)
        for column in JobPostingRecord.__table__.columns
        if column.key != "last_seen_at"
    }


@pytest.fixture
async def saver(settings: Settings, database: Database) -> AsyncGenerator[Database]:
    saver = Database(
        settings.model_copy(update={"db_statement_timeout_seconds": 2}),
        SAVER_NAME,
        pool_size=1,
        max_overflow=0,
    )
    yield saver
    await saver.dispose()


async def test_the_first_refresh_saves_every_posting(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database)

    summary = await refresh(
        database, settings, board_id, feed(greenhouse_job(1), greenhouse_job(2))
    )

    assert summary == RefreshSummary(new=2, rejected=0)
    postings = await stored_postings(database)
    assert postings.keys() == {"1", "2"}
    first = postings["1"]
    board = await stored_board(database, board_id)
    assert first.board_id == board_id
    assert first.company == "Example Orchard"
    assert first.title == "Gardener 1"
    assert first.locations == ["Lisbon", "Porto"]
    assert first.workplace is None
    assert first.description == "Grow things."
    assert first.url == "https://jobs.example.com/orchard/1"
    assert first.source_published_at == datetime(2026, 3, 2, 9, tzinfo=UTC)
    assert first.source_updated_at == datetime(2026, 3, 3, 9, tzinfo=UTC)
    assert first.first_seen_at == first.last_seen_at == board.last_succeeded_at
    assert first.closed_at is None
    assert board.last_checked_at == board.last_succeeded_at
    assert board.last_failure is None


async def test_an_identical_refresh_changes_only_when_postings_were_last_seen(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database)
    jobs = feed(greenhouse_job(1), greenhouse_job(2, company_name=None, first_published=None))
    await refresh(database, settings, board_id, jobs)
    before = await stored_postings(database)

    summary = await refresh(database, settings, board_id, jobs)

    after = await stored_postings(database)
    assert summary == RefreshSummary(rejected=0)
    for key, posting in after.items():
        assert stored_fields(posting) == stored_fields(before[key])
        assert posting.last_seen_at > before[key].last_seen_at


@pytest.mark.parametrize(
    "change",
    [
        {"title": "Head Gardener"},
        {"content": "&lt;p&gt;Grow other things.&lt;/p&gt;"},
        {"company_name": None},
        {"location": {"name": "Porto"}},
        {"absolute_url": "https://jobs.example.com/moved"},
        {"first_published": None},
        {"updated_at": "2026-04-01T09:00:00+00:00"},
    ],
    ids=["title", "text", "company", "location", "link", "published", "updated"],
)
async def test_a_different_posting_counts_as_changed(
    database: Database, settings: Settings, change: dict[str, JsonValue]
) -> None:
    board_id = await add(database)
    await refresh(database, settings, board_id, feed(greenhouse_job(1), greenhouse_job(2)))
    before = (await stored_postings(database))["1"]

    summary = await refresh(
        database, settings, board_id, feed(greenhouse_job(1, **change), greenhouse_job(2))
    )

    after = (await stored_postings(database))["1"]
    assert summary == RefreshSummary(changed=1, rejected=0)
    assert stored_fields(after) != stored_fields(before)
    assert after.first_seen_at == before.first_seen_at


async def test_a_different_workplace_counts_as_changed(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database, JobBoardAddress(platform="ashby", name="example-orchard"))

    def ashby(workplace: str) -> Respond:
        job = {
            "id": "a1",
            "title": "Gardener",
            "jobUrl": "https://jobs.example.com/a1",
            "isListed": True,
            "workplaceType": workplace,
        }
        return lambda request: httpx2.Response(200, json={"jobs": [job]})

    await refresh(database, settings, board_id, ashby("Remote"))

    summary = await refresh(database, settings, board_id, ashby("OnSite"))

    assert summary == RefreshSummary(changed=1, rejected=0)
    assert (await stored_postings(database))["a1"].workplace == "onsite"


async def test_a_posting_that_leaves_is_closed_and_one_that_returns_is_reopened(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database)
    both = feed(greenhouse_job(1), greenhouse_job(2))
    await refresh(database, settings, board_id, both)
    first_seen = (await stored_postings(database))["2"].first_seen_at

    gone = await refresh(database, settings, board_id, feed(greenhouse_job(1)))
    closed_at = (await stored_postings(database))["2"].closed_at
    still_gone = await refresh(database, settings, board_id, feed(greenhouse_job(1)))
    kept_closed_at = (await stored_postings(database))["2"].closed_at
    back = await refresh(database, settings, board_id, both)

    returned = (await stored_postings(database))["2"]
    assert gone == RefreshSummary(closed=1, rejected=0)
    assert still_gone == RefreshSummary(rejected=0)
    assert closed_at is not None
    assert kept_closed_at == closed_at
    assert back == RefreshSummary(reopened=1, rejected=0)
    assert returned.closed_at is None
    assert returned.first_seen_at == first_seen
    assert returned.last_seen_at > closed_at


async def test_a_posting_that_returns_with_new_text_is_reopened_and_changed(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database)
    await refresh(database, settings, board_id, feed(greenhouse_job(1)))
    await refresh(database, settings, board_id, feed())

    summary = await refresh(database, settings, board_id, feed(greenhouse_job(1, title="New")))

    assert summary == RefreshSummary(changed=1, reopened=1, rejected=0)


async def test_an_empty_board_closes_what_it_had(database: Database, settings: Settings) -> None:
    board_id = await add(database)
    await refresh(database, settings, board_id, feed(greenhouse_job(1), greenhouse_job(2)))

    summary = await refresh(database, settings, board_id, feed())

    assert summary == RefreshSummary(closed=2, rejected=0)
    assert await open_ids(database) == set()
    assert len(await stored_postings(database)) == 2


@pytest.mark.parametrize(
    "broken",
    [
        {"title": None},
        {"title": "x" * 1001},
        {"company_name": "x" * 1001},
        {"location": {"name": "x" * 1001}},
        {"location": {"name": ";".join(str(number) for number in range(501))}},
        {"content": "x" * 500_001},
        {"content": "a&#38;b\x00"},
        {"title": "a\x00b"},
        {"first_published": "0001-01-01T00:00:00+14:00"},
        {"updated_at": "9999-12-31T23:59:59-14:00"},
    ],
    ids=[
        "no title",
        "long title",
        "long company",
        "long location",
        "many locations",
        "long text",
        "nul in text",
        "nul in title",
        "ancient date",
        "far future date",
    ],
)
async def test_a_rejected_posting_is_not_closed(
    database: Database, settings: Settings, broken: dict[str, JsonValue]
) -> None:
    board_id = await add(database)
    await refresh(database, settings, board_id, feed(greenhouse_job(1), greenhouse_job(2)))
    before = (await stored_postings(database))["1"]

    summary = await refresh(database, settings, board_id, feed(greenhouse_job(1, **broken)))

    assert summary == RefreshSummary(closed=1, rejected=1)
    assert await open_ids(database) == {"1"}
    assert stored_fields((await stored_postings(database))["1"]) == stored_fields(before)


@pytest.mark.parametrize("nameless", [{"title": "no id"}, "not an object"])
async def test_a_rejected_posting_without_an_id_stops_every_closing(
    database: Database, settings: Settings, nameless: JsonValue
) -> None:
    board_id = await add(database)
    await refresh(database, settings, board_id, feed(greenhouse_job(1), greenhouse_job(2)))

    summary = await refresh(database, settings, board_id, feed(greenhouse_job(3), nameless))

    assert summary == RefreshSummary(new=1, rejected=1)
    assert await open_ids(database) == {"1", "2", "3"}


@dataclass(frozen=True)
class Failure:
    handler: Respond
    error: type[JobFeedError]
    code: str
    retry_after_seconds: float | None = None


@pytest.mark.parametrize(
    "failure",
    [
        Failure(answer(404), BoardNotFoundError, "board_not_found"),
        Failure(
            answer(429, **{"Retry-After": "90"}), BoardUnavailableError, "board_unavailable", 90
        ),
        Failure(answer(503), BoardUnavailableError, "board_unavailable"),
        Failure(answer(200), FeedResponseInvalidError, "response_invalid"),
    ],
    ids=["removed", "rate limited", "server error", "unreadable"],
)
async def test_a_failed_read_is_recorded_and_closes_nothing(
    database: Database, settings: Settings, failure: Failure
) -> None:
    board_id = await add(database)
    await refresh(database, settings, board_id, feed(greenhouse_job(1)))
    succeeded = await stored_board(database, board_id)

    with pytest.raises(failure.error) as raised:
        await refresh(database, settings, board_id, failure.handler)

    failed = await stored_board(database, board_id)
    assert getattr(raised.value, "retry_after_seconds", None) == failure.retry_after_seconds
    assert failed.last_failure == failure.code
    assert failed.last_checked_at is not None
    assert succeeded.last_checked_at is not None
    assert failed.last_checked_at > succeeded.last_checked_at
    assert failed.last_succeeded_at == succeeded.last_succeeded_at
    assert await open_ids(database) == {"1"}

    await refresh(database, settings, board_id, feed(greenhouse_job(1)))
    assert (await stored_board(database, board_id)).last_failure is None


async def test_a_board_name_the_site_cannot_have_is_recorded(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database, JobBoardAddress(platform="greenhouse", name="with space"))

    with pytest.raises(BoardNameInvalidError):
        await refresh(database, settings, board_id, feed())

    assert (await stored_board(database, board_id)).last_failure == "board_name_invalid"


async def test_no_database_session_is_held_while_the_feed_is_read(
    database: Database, settings: Settings, saver: Database
) -> None:
    board_id = await add(database)

    async def handler(request: httpx2.Request) -> httpx2.Response:
        async with asyncio.timeout(5):
            await saver.ping()
        return httpx2.Response(200, json={"jobs": [greenhouse_job(1)]})

    assert (await refresh(saver, settings, board_id, handler)).new == 1


async def test_an_unknown_board_is_an_error_before_any_request(
    database: Database, settings: Settings
) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise AssertionError("no request expected")

    with pytest.raises(JobBoardNotFoundError):
        await refresh(database, settings, uuid7(), handler)


async def test_a_crash_while_reading_leaves_the_board_as_it_was(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database)

    def crash(request: httpx2.Request) -> httpx2.Response:
        raise RuntimeError("crash")

    with pytest.raises(RuntimeError):
        await refresh(database, settings, board_id, crash)

    board = await stored_board(database, board_id)
    assert board.last_checked_at is None
    assert board.last_failure is None


@pytest.mark.parametrize(
    ("address", "location", "payload"),
    [
        (
            JobBoardAddress(platform="ashby", name="Example Orchard"),
            "api.ashbyhq.com/posting-api/job-board/example%20orchard",
            {
                "jobs": [
                    {
                        "id": "a1",
                        "title": "Gardener",
                        "jobUrl": "https://jobs.example.com/a1",
                        "isListed": True,
                        "isRemote": True,
                    }
                ]
            },
        ),
        (
            JobBoardAddress(platform="lever", name="example-orchard", region="eu"),
            "api.eu.lever.co/v0/postings/example-orchard",
            [{"id": "a1", "text": "Gardener", "hostedUrl": "https://jobs.example.com/a1"}],
        ),
    ],
    ids=["ashby", "lever eu"],
)
async def test_each_board_is_read_from_its_own_site(
    database: Database,
    settings: Settings,
    address: JobBoardAddress,
    location: str,
    payload: JsonValue,
) -> None:
    board_id = await add(database, address)
    asked: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        path = request.url.raw_path.decode().partition("?")[0]
        asked.append(request.url.host + path)
        return httpx2.Response(200, json=payload)

    summary = await refresh(database, settings, board_id, handler)

    assert summary.new == 1
    assert asked == [location]


async def test_the_same_id_on_two_boards_is_two_postings(
    database: Database, settings: Settings
) -> None:
    first = await add(database)
    second = await add(database, JobBoardAddress(platform="greenhouse", name="other-orchard"))
    await refresh(database, settings, first, feed(greenhouse_job(1)))

    summary = await refresh(database, settings, second, feed(greenhouse_job(1, title="Other")))
    await refresh(database, settings, second, feed())

    async with database.unit_of_work() as session:
        records = (await session.scalars(select(JobPostingRecord))).all()
    assert summary.new == 1
    assert {(record.board_id, record.closed_at is None) for record in records} == {
        (first, True),
        (second, False),
    }


async def slow_refresh(
    database: Database, settings: Settings, board_id: UUID, handler: Respond
) -> tuple[asyncio.Task[RefreshSummary], asyncio.Event]:
    asked = asyncio.Event()
    release = asyncio.Event()

    async def held(request: httpx2.Request) -> httpx2.Response:
        asked.set()
        await release.wait()
        return handler(request)

    task = asyncio.create_task(refresh(database, settings, board_id, held))
    await asked.wait()
    return task, release


async def test_an_older_read_that_finishes_last_changes_nothing(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database)
    old, release = await slow_refresh(
        database, settings, board_id, feed(greenhouse_job(1, title="Old"), greenhouse_job(2))
    )
    await refresh(database, settings, board_id, feed(greenhouse_job(1), greenhouse_job(3)))
    newer = await stored_board(database, board_id)

    release.set()

    assert await old == RefreshSummary(rejected=0, superseded=True)
    postings = await stored_postings(database)
    assert await open_ids(database) == {"1", "3"}
    assert postings.keys() == {"1", "3"}
    assert postings["1"].title == "Gardener 1"
    assert (await stored_board(database, board_id)).last_succeeded_at == newer.last_succeeded_at


async def test_an_older_failure_does_not_replace_a_newer_success(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database)
    old, release = await slow_refresh(database, settings, board_id, answer(503))
    await refresh(database, settings, board_id, feed(greenhouse_job(1)))
    newer = await stored_board(database, board_id)

    release.set()

    with pytest.raises(BoardUnavailableError):
        await old
    board = await stored_board(database, board_id)
    assert board.last_failure is None
    assert board.last_checked_at == newer.last_checked_at


async def test_an_older_success_is_saved_and_the_newer_failure_stays(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database)
    old, release = await slow_refresh(database, settings, board_id, feed(greenhouse_job(1)))
    with pytest.raises(BoardUnavailableError):
        await refresh(database, settings, board_id, answer(503))
    failed = await stored_board(database, board_id)

    release.set()

    assert (await old).new == 1
    board = await stored_board(database, board_id)
    assert board.last_failure == "board_unavailable"
    assert board.last_checked_at == failed.last_checked_at
    assert board.last_succeeded_at is not None
    assert board.last_checked_at is not None
    assert board.last_succeeded_at < board.last_checked_at


async def test_many_refreshes_at_once_leave_one_row_for_each_posting(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database)
    jobs = [greenhouse_job(number) for number in range(1200)]
    feeds = [feed(*jobs), feed(*reversed(jobs))] * 3

    summaries = await asyncio.gather(
        *(refresh(database, settings, board_id, handler) for handler in feeds)
    )

    assert sum(summary.new for summary in summaries) == 1200
    assert sum(summary.changed + summary.closed + summary.reopened for summary in summaries) == 0
    assert len(await stored_postings(database)) == 1200


async def saver_is_waiting_for_a_lock(database: Database) -> bool:
    async with database.unit_of_work() as session:
        waiting = await session.scalar(
            text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() "
                "AND application_name = :name AND wait_event_type = 'Lock'"
            ),
            {"name": SAVER_NAME},
        )
    return bool(waiting == 1)


@pytest.mark.parametrize(
    ("lose_the_connection", "error"),
    [(False, exc.OperationalError), (True, DATABASE_UNAVAILABLE)],
    ids=["statement timeout", "lost connection"],
)
async def test_a_save_that_fails_part_way_saves_nothing(
    database: Database,
    settings: Settings,
    saver: Database,
    lose_the_connection: bool,
    error: type[Exception] | tuple[type[Exception], ...],
) -> None:
    board_id = await add(database)
    await refresh(database, settings, board_id, feed(*map(greenhouse_job, range(600))))
    before = await stored_board(database, board_id)
    changed = feed(*(greenhouse_job(number, title="Renamed") for number in range(1, 601)))

    async with database.unit_of_work() as blocker:
        await blocker.execute(
            text("SELECT 1 FROM job_postings WHERE external_id = '550' FOR UPDATE")
        )
        saving = asyncio.create_task(refresh(saver, settings, board_id, changed))
        await eventually(lambda: saver_is_waiting_for_a_lock(database))
        if lose_the_connection:
            await blocker.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND application_name = :name"
                ),
                {"name": SAVER_NAME},
            )
        with pytest.raises(error):
            await saving

    postings = await stored_postings(database)
    assert len(postings) == 600
    assert all(posting.title.startswith("Gardener") for posting in postings.values())
    assert all(posting.closed_at is None for posting in postings.values())
    assert (await stored_board(database, board_id)).last_succeeded_at == before.last_succeeded_at


LINK = "https://job-boards.greenhouse.io/example-orchard"


async def add_from_link(
    database: Database, settings: Settings, link: str, handler: Handler
) -> JobBoard:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        return await add_job_board_from_link(link, database=database, http=http, settings=settings)


async def stored_boards(database: Database) -> list[JobBoardRecord]:
    async with database.unit_of_work() as session:
        return list(await session.scalars(select(JobBoardRecord)))


def no_request(request: httpx2.Request) -> httpx2.Response:
    raise AssertionError("no request expected")


async def test_a_board_from_a_link_is_read_once_and_stored_with_its_postings(
    database: Database, settings: Settings
) -> None:
    asked: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        asked.append(request.url.host + request.url.path)
        return httpx2.Response(200, json={"jobs": [greenhouse_job(1), greenhouse_job(2)]})

    board = await add_from_link(
        database, settings, "boards.eu.greenhouse.io/Example-Orchard/jobs/1", handler
    )

    assert asked == ["boards-api.greenhouse.io/v1/boards/example-orchard/jobs"]
    assert (board.platform, board.name, board.region) == ("greenhouse", "example-orchard", None)
    [record] = await stored_boards(database)
    assert record.id == board.id
    assert record.last_succeeded_at is not None
    assert record.last_checked_at == record.last_succeeded_at
    assert record.last_failure is None
    assert await open_ids(database) == {"1", "2"}
    assert await refresh(
        database, settings, board.id, feed(greenhouse_job(1), greenhouse_job(2))
    ) == RefreshSummary(rejected=0)


async def test_a_board_with_no_open_jobs_is_stored(database: Database, settings: Settings) -> None:
    board = await add_from_link(database, settings, LINK, feed())

    assert [record.id for record in await stored_boards(database)] == [board.id]
    assert await stored_postings(database) == {}


def refuse_the_connection(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("refused", request=request)


@pytest.mark.parametrize(
    "failure",
    [
        Failure(answer(404), BoardNotFoundError, "board_not_found"),
        Failure(
            answer(429, **{"Retry-After": "90"}), BoardUnavailableError, "board_unavailable", 90
        ),
        Failure(refuse_the_connection, BoardUnavailableError, "board_unavailable"),
        Failure(answer(200), FeedResponseInvalidError, "response_invalid"),
    ],
    ids=["missing", "rate limited", "unreachable", "unreadable"],
)
async def test_a_board_that_cannot_be_read_is_not_stored(
    database: Database, settings: Settings, failure: Failure
) -> None:
    with pytest.raises(failure.error) as raised:
        await add_from_link(database, settings, LINK, failure.handler)

    assert getattr(raised.value, "retry_after_seconds", None) == failure.retry_after_seconds
    assert await stored_boards(database) == []


@pytest.mark.parametrize(
    ("link", "error"),
    [
        ("https://example.com/careers", UnsupportedSiteError),
        ("boards.greenhouse.io/example.orchard", BoardNameInvalidError),
    ],
)
async def test_a_refused_link_requests_and_stores_nothing(
    database: Database, settings: Settings, link: str, error: type[Exception]
) -> None:
    with pytest.raises(error):
        await add_from_link(database, settings, link, no_request)

    assert await stored_boards(database) == []


@pytest.mark.parametrize(
    "link",
    [LINK, "boards.greenhouse.io/EXAMPLE-ORCHARD"],
    ids=["same link", "other capitals"],
)
async def test_a_stored_board_is_reported_and_left_alone(
    database: Database, settings: Settings, link: str
) -> None:
    await add_from_link(database, settings, LINK, feed(greenhouse_job(1)))
    [before] = await stored_boards(database)

    with pytest.raises(JobBoardExistsError):
        await add_from_link(database, settings, link, no_request)

    [after] = await stored_boards(database)
    assert after.last_succeeded_at == before.last_succeeded_at
    assert await open_ids(database) == {"1"}


async def test_two_people_adding_one_board_at_once_store_it_once(
    database: Database, settings: Settings
) -> None:
    both_reading = asyncio.Barrier(2)

    async def handler(request: httpx2.Request) -> httpx2.Response:
        async with asyncio.timeout(5):
            await both_reading.wait()
        return httpx2.Response(200, json={"jobs": [greenhouse_job(1)]})

    results = await asyncio.gather(
        add_from_link(database, settings, LINK, handler),
        add_from_link(database, settings, LINK.upper(), handler),
        return_exceptions=True,
    )

    assert sorted(type(result).__name__ for result in results) == [
        "JobBoard",
        "JobBoardExistsError",
    ]
    assert len(await stored_boards(database)) == 1
    assert len(await stored_postings(database)) == 1


async def test_no_database_session_is_held_while_a_new_board_is_read(
    database: Database, settings: Settings, saver: Database
) -> None:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        async with asyncio.timeout(5):
            await saver.ping()
        return httpx2.Response(200, json={"jobs": []})

    assert (await add_from_link(saver, settings, LINK, handler)).name == "example-orchard"


async def test_a_board_whose_postings_cannot_be_saved_is_not_stored(
    database: Database, settings: Settings, saver: Database
) -> None:
    async with database.unit_of_work() as blocker:
        await blocker.execute(text("LOCK TABLE job_postings IN EXCLUSIVE MODE"))
        with pytest.raises(exc.OperationalError):
            await add_from_link(saver, settings, LINK, feed(greenhouse_job(1)))

    assert await stored_boards(database) == []


async def board_names(database: Database) -> dict[tuple[str, str | None, str], str | None]:
    async with database.unit_of_work() as session:
        rows = await session.scalars(select(JobBoardRecord))
        return {(row.platform, row.region, row.name): row.company for row in rows}


async def test_every_shipped_company_is_stored_once_under_its_name(
    database: Database, settings: Settings
) -> None:
    assert await add_starter_boards(database=database, settings=settings) == len(
        starter_companies()
    )
    assert await add_starter_boards(database=database, settings=settings) == 0

    assert await board_names(database) == {
        (it.address.platform, it.address.region, it.address.name): it.company
        for it in starter_companies()
    }


async def test_no_starter_company_is_stored_when_the_setting_is_off(
    database: Database, settings: Settings
) -> None:
    off = settings.model_copy(update={"starter_companies": False})

    assert await add_starter_boards(database=database, settings=off) == 0

    assert await board_names(database) == {}


async def test_a_company_taken_off_the_list_keeps_its_board(
    database: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    await add_starter_boards(database=database, settings=settings)
    stored = await board_names(database)
    shorter = starter_companies()[1:]
    monkeypatch.setattr(job_boards, "starter_companies", lambda: shorter)

    assert await add_starter_boards(database=database, settings=settings) == 0

    assert await board_names(database) == stored


PLACED_JOBS = (
    greenhouse_job(1, location={"name": "Austin, TX; Pune"}),
    greenhouse_job(2, location={"name": "Berlin"}),
    greenhouse_job(3, location={"name": "Anywhere"}),
    greenhouse_job(4, location=None),
)


async def assert_places_are_those_read(database: Database) -> None:
    postings = await stored_postings(database)
    assert postings.keys() == {"1", "2", "3", "4"}
    for posting in postings.values():
        places = read_job_places(tuple(posting.locations))
        assert (posting.markets, posting.has_unplaced_text) == (
            sorted(places.markets),
            places.has_unplaced_text,
        )
    assert postings["1"].markets == ["india", "us"]


async def add_by_link(database: Database, settings: Settings, handler: Handler) -> JobBoard:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        return await add_job_board_from_link(
            "https://boards.greenhouse.io/example-orchard",
            database=database,
            http=http,
            settings=settings,
        )


async def test_a_refresh_stores_the_places_of_each_posting(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database)

    await refresh(database, settings, board_id, feed(*PLACED_JOBS))

    await assert_places_are_those_read(database)


async def test_adding_a_board_by_link_stores_the_places_of_each_posting(
    database: Database, settings: Settings
) -> None:
    await add_by_link(database, settings, feed(*PLACED_JOBS))

    await assert_places_are_those_read(database)


async def test_a_better_reader_corrects_an_unchanged_posting_at_the_next_refresh(
    database: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    board_id = await add(database)
    jobs = feed(greenhouse_job(1, location={"name": "Berlin"}))
    await refresh(database, settings, board_id, jobs)
    before = (await stored_postings(database))["1"]
    assert (before.markets, before.has_unplaced_text) == ([], False)
    better = JobPlaces(markets=frozenset({"india"}), has_unplaced_text=True)
    monkeypatch.setattr(listing_reading, "read_job_places", lambda locations: better)

    summary = await refresh(database, settings, board_id, jobs)

    after = (await stored_postings(database))["1"]
    assert summary == RefreshSummary(rejected=0)
    assert (after.markets, after.has_unplaced_text) == (["india"], True)


async def test_a_different_location_brings_its_places_with_it(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database)
    await refresh(database, settings, board_id, feed(greenhouse_job(1)))

    summary = await refresh(
        database, settings, board_id, feed(greenhouse_job(1, location={"name": "Pune"}))
    )

    after = (await stored_postings(database))["1"]
    assert summary == RefreshSummary(changed=1, rejected=0)
    assert (after.markets, after.has_unplaced_text) == (["india"], False)


@dataclass(frozen=True)
class HeldReading:
    reader: str
    real: Callable[..., object]
    by_link: bool


@pytest.mark.parametrize(
    "case",
    [
        HeldReading(reader, real, by_link)
        for reader, real in (
            ("read_job_places", read_job_places),
            ("read_experience_asked", read_experience_asked),
        )
        for by_link in (False, True)
    ],
    ids=lambda case: f"{case.reader}, {'add by link' if case.by_link else 'refresh'}",
)
async def test_the_loop_runs_and_no_session_is_held_while_postings_are_read(
    database: Database,
    settings: Settings,
    saver: Database,
    monkeypatch: pytest.MonkeyPatch,
    case: HeldReading,
) -> None:
    board_id = None if case.by_link else await add(database)
    loop = asyncio.get_running_loop()
    reading = asyncio.Event()
    release = threading.Event()
    released: list[bool] = []

    def held(*arguments: object) -> object:
        loop.call_soon_threadsafe(reading.set)
        released.append(release.wait(5))
        return case.real(*arguments)

    monkeypatch.setattr(listing_reading, case.reader, held)
    jobs = feed(greenhouse_job(1))
    saving: asyncio.Task[object] = asyncio.create_task(
        add_by_link(saver, settings, jobs)
        if board_id is None
        else refresh(saver, settings, board_id, jobs)
    )

    async with asyncio.timeout(5):
        await reading.wait()
        await saver.ping()
    release.set()
    await saving

    assert released == [True]
    assert (await stored_postings(database)).keys() == {"1"}


FIVE_YEARS = "You have 5+ years of experience in pruning."


async def stored_experience(database: Database) -> dict[str, tuple[str, float | None, str | None]]:
    postings = await stored_postings(database)
    return {
        key: (it.experience_state, it.experience_minimum_years, it.experience_evidence)
        for key, it in postings.items()
    }


async def test_a_refresh_keeps_the_years_each_posting_asks_for(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database)
    jobs = feed(
        greenhouse_job(1, content=f"<p>{FIVE_YEARS}</p>"),
        greenhouse_job(2),
        greenhouse_job(3, content="<p>Several years of experience.</p>"),
    )
    await refresh(database, settings, board_id, jobs)

    assert await stored_experience(database) == {
        "1": ("decided", 5, FIVE_YEARS),
        "2": ("none_stated", None, None),
        "3": ("unclear", None, None),
    }
    before = {key: stored_fields(it) for key, it in (await stored_postings(database)).items()}

    summary = await refresh(database, settings, board_id, jobs)

    assert summary == RefreshSummary(rejected=0)
    after = {key: stored_fields(it) for key, it in (await stored_postings(database)).items()}
    assert after == before


async def test_a_changed_description_changes_the_reading_with_the_content(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database)
    await refresh(database, settings, board_id, feed(greenhouse_job(1)))

    summary = await refresh(
        database, settings, board_id, feed(greenhouse_job(1, content=f"<p>{FIVE_YEARS}</p>"))
    )

    assert summary == RefreshSummary(changed=1, rejected=0)
    assert await stored_experience(database) == {"1": ("decided", 5, FIVE_YEARS)}


async def test_a_posting_stored_unread_is_read_at_the_next_refresh(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database)
    jobs = feed(greenhouse_job(1, content=f"<p>{FIVE_YEARS}</p>"))
    await refresh(database, settings, board_id, jobs)
    async with database.unit_of_work() as session:
        await session.execute(
            text(
                "UPDATE job_postings SET experience_state = DEFAULT, "
                "experience_minimum_years = NULL, experience_evidence = NULL"
            )
        )
    assert await stored_experience(database) == {"1": ("unread", None, None)}

    summary = await refresh(database, settings, board_id, jobs)

    assert summary == RefreshSummary(rejected=0)
    assert await stored_experience(database) == {"1": ("decided", 5, FIVE_YEARS)}


async def test_a_better_reader_corrects_stored_rows_without_counting_them_as_changed(
    database: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    board_id = await add(database)
    jobs = feed(greenhouse_job(1, content=f"<p>{FIVE_YEARS}</p>"))
    await refresh(database, settings, board_id, jobs)
    before = (await stored_postings(database))["1"]

    def better(title: str, description: str) -> ExperienceAsked:
        return ExperienceAsked(demands=(), deciding=None, unread_sentences=("Pruning.",))

    monkeypatch.setattr(listing_reading, "read_experience_asked", better)

    summary = await refresh(database, settings, board_id, jobs)

    assert summary == RefreshSummary(rejected=0)
    assert await stored_experience(database) == {"1": ("unclear", None, None)}
    after = (await stored_postings(database))["1"]
    assert (after.description, after.source_updated_at, after.first_seen_at) == (
        before.description,
        before.source_updated_at,
        before.first_seen_at,
    )


def column_values(record: JobBoardRecord | JobPostingRecord) -> dict[str, object]:
    return {column.key: getattr(record, column.key) for column in record.__table__.columns}


async def stored_rows(database: Database) -> dict[str, dict[str, object]]:
    postings = await stored_postings(database)
    return {key: column_values(posting) for key, posting in postings.items()}


async def test_a_reader_that_breaks_fails_the_refresh_and_stores_nothing(
    database: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    board_id = await add(database)
    await refresh(database, settings, board_id, feed(*map(greenhouse_job, range(25))))
    board = await stored_board(database, board_id)
    postings = await stored_rows(database)
    broken = RuntimeError("the reader broke")

    def breaking(title: str, description: str) -> ExperienceAsked:
        if title == "Gardener 15":
            raise broken
        return read_experience_asked(title, description)

    monkeypatch.setattr(listing_reading, "read_experience_asked", breaking)
    changed = (greenhouse_job(number, content=f"<p>{FIVE_YEARS}</p>") for number in range(1, 26))

    with pytest.raises(RuntimeError) as raised:
        await refresh(database, settings, board_id, feed(*changed))

    assert raised.value is broken
    assert column_values(await stored_board(database, board_id)) == column_values(board)
    assert await stored_rows(database) == postings
