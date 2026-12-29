import json
from base64 import urlsafe_b64decode, urlsafe_b64encode
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, func, update
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db import open_jobs as db_open_jobs
from applywell.db.accounts import AccountNotFoundError
from applywell.db.connection import Database
from applywell.db.job_decisions import JobNotFoundError
from applywell.db.models import JobBoardRecord, JobPostingRecord, SubmissionRecord
from applywell.schemas.job_decisions import Decision
from applywell.schemas.jobs import Workplace
from applywell.schemas.open_jobs import (
    AccountJob,
    JobFilter,
    JobSummary,
    ListMoment,
    OpenJobsPage,
    OpenJobsPosition,
    OpenListing,
    ShownJob,
)
from applywell.schemas.profile import Level, Market, Markets, ProposedFact
from applywell.services import open_jobs
from applywell.services.job_decisions import decide_on_job
from applywell.services.open_jobs import (
    InvalidCursorError,
    NoMarketsChosenError,
    read_job,
    read_open_jobs,
)
from applywell.services.profile import save_user_fact
from tests.conftest import add_account
from tests.proposed_facts import propose_facts

SEEN = datetime(2026, 3, 1, 12, tzinfo=UTC)
TODAY = SEEN.date()


def days_before(days: int) -> datetime:
    return SEEN - timedelta(days=days)


async def add_board(database: Database, name: str, company: str | None = None) -> UUID:
    async with database.unit_of_work() as session:
        board = JobBoardRecord(platform="greenhouse", name=name, company=company)
        session.add(board)
        await session.flush()
        return board.id


@dataclass(frozen=True, kw_only=True)
class Job:
    published: datetime | None = None
    seen: datetime = SEEN
    last_seen: datetime | None = None
    markets: tuple[Market, ...] = ("us",)
    unplaced: bool = False
    company: str | None = None
    closed: bool = False
    job_id: UUID | None = None
    same_job: UUID | None = None
    places: tuple[str, ...] = ("Austin, TX", "Remote")
    description: str = "Grow things."
    experience: str = "unread"
    asks_years: float | None = None
    levels: tuple[Level, ...] = ()
    workplaces: tuple[Workplace, ...] = ()
    cities: tuple[str, ...] | None = None
    external_id: str | None = None


async def add_job(database: Database, board_id: UUID, title: str, job: Job = Job()) -> UUID:
    async with database.unit_of_work() as session:
        record = JobPostingRecord(
            id=job.job_id or uuid4(),
            same_job_id=job.same_job or uuid4(),
            board_id=board_id,
            external_id=job.external_id or str(uuid4()),
            company=job.company,
            title=title,
            locations=list(job.places),
            markets=list(job.markets),
            has_unplaced_text=job.unplaced,
            workplace="hybrid",
            description=job.description,
            experience_state="decided" if job.asks_years is not None else job.experience,
            experience_minimum_years=job.asks_years,
            experience_evidence=None if job.asks_years is None else "Years asked.",
            stated_levels=list(job.levels),
            stated_workplaces=list(job.workplaces),
            stated_cities=None if job.cities is None else list(job.cities),
            url="https://jobs.example.com/1",
            source_published_at=job.published,
            first_seen_at=job.seen,
            last_seen_at=job.last_seen or job.seen,
            closed_at=job.seen if job.closed else None,
        )
        session.add(record)
        return record.id


async def choose(database: Database, account_id: UUID, *markets: Market) -> None:
    await save_user_fact(account_id, Markets(markets=frozenset(markets)), database=database)


async def decide(database: Database, account_id: UUID, job_id: UUID, action: Decision) -> None:
    await decide_on_job(account_id, job_id, action, database=database)


async def read(database: Database, account_id: UUID, cursor: str | None = None) -> OpenJobsPage:
    return await read_open_jobs(account_id, cursor=cursor, today=TODAY, database=database)


def titles(page: OpenJobsPage) -> list[str]:
    return [shown.job.title for shown in page.jobs]


async def read_pages(database: Database, account_id: UUID) -> list[OpenJobsPage]:
    pages = [await read(database, account_id)]
    while pages[-1].next_cursor is not None:
        pages.append(await read(database, account_id, pages[-1].next_cursor))
    return pages


@pytest.fixture
async def board_id(database: Database) -> UUID:
    return await add_board(database, "example-orchard", "Example Orchard")


@pytest.fixture
async def american(database: Database, account_id: UUID) -> UUID:
    await choose(database, account_id, "us")
    return account_id


@pytest.fixture
def pages_of_two(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(open_jobs, "OPEN_JOBS_PAGE_SIZE", 2)


async def test_a_listed_job_carries_what_a_card_shows(
    database: Database, american: UUID, board_id: UUID
) -> None:
    job_id = await add_job(database, board_id, "Gardener", Job(published=days_before(1)))

    page = await read(database, american)

    assert page == OpenJobsPage(
        jobs=(
            ShownJob(
                job=JobSummary(
                    id=job_id,
                    title="Gardener",
                    company="Example Orchard",
                    places=("Austin, TX", "Remote"),
                    place_unclear=False,
                    workplace="hybrid",
                    published_at=days_before(1),
                    url="https://jobs.example.com/1",
                )
            ),
        ),
        total=1,
        left_out=0,
        next_cursor=None,
        view="all",
        preferences_saved=False,
        by_skills=False,
        skill_search="up_to_date",
        moment=page.moment,
        profile_version=page.profile_version,
        companies_avoided=False,
    )


async def test_the_company_is_the_boards_then_the_postings_then_unknown(
    database: Database, american: UUID, board_id: UUID
) -> None:
    nameless = await add_board(database, "technical-name")
    await add_job(database, board_id, "board", Job(company="Said", published=days_before(1)))
    await add_job(database, nameless, "posting", Job(company="Said", published=days_before(2)))
    await add_job(database, nameless, "neither", Job(published=days_before(3)))

    page = await read(database, american)

    assert [shown.job.company for shown in page.jobs] == ["Example Orchard", "Said", None]


def nothing_to_show(moment: ListMoment, profile_version: str) -> OpenJobsPage:
    return OpenJobsPage(
        jobs=(),
        total=0,
        left_out=0,
        next_cursor=None,
        view="all",
        preferences_saved=False,
        by_skills=False,
        skill_search="up_to_date",
        moment=moment,
        profile_version=profile_version,
        companies_avoided=False,
    )


async def test_no_jobs_is_an_empty_page(database: Database, american: UUID) -> None:
    page = await read(database, american)

    assert page == nothing_to_show(page.moment, page.profile_version)


@pytest.mark.parametrize(
    ("chosen", "expected"),
    [
        (
            ("us",),
            {
                "us": False,
                "both": False,
                "partly read us": False,
                "partly read india": True,
                "unclear": True,
            },
        ),
        (
            ("india",),
            {
                "india": False,
                "both": False,
                "partly read us": True,
                "partly read india": False,
                "unclear": True,
            },
        ),
        (
            ("us", "india"),
            {
                "us": False,
                "india": False,
                "both": False,
                "partly read us": False,
                "partly read india": False,
                "unclear": True,
            },
        ),
    ],
)
async def test_jobs_of_the_chosen_countries_and_unclear_places_are_listed(
    database: Database,
    account_id: UUID,
    board_id: UUID,
    chosen: tuple[Market, ...],
    expected: dict[str, bool],
) -> None:
    await choose(database, account_id, *chosen)
    await add_job(database, board_id, "us", Job(markets=("us",)))
    await add_job(database, board_id, "india", Job(markets=("india",)))
    await add_job(database, board_id, "both", Job(markets=("india", "us")))
    await add_job(database, board_id, "partly read us", Job(markets=("us",), unplaced=True))
    await add_job(database, board_id, "partly read india", Job(markets=("india",), unplaced=True))
    await add_job(database, board_id, "unclear", Job(markets=(), unplaced=True))
    await add_job(database, board_id, "elsewhere", Job(markets=()))
    await add_job(database, board_id, "closed", Job(closed=True))

    page = await read(database, account_id)

    assert {shown.job.title: shown.job.place_unclear for shown in page.jobs} == expected
    assert page.total == len(expected)


async def test_a_decided_job_leaves_only_that_accounts_list(
    database: Database, american: UUID, board_id: UUID
) -> None:
    other = await add_account(database, "other@example.com")
    await choose(database, other, "us")
    apply = await add_job(database, board_id, "apply", Job(published=days_before(1)))
    skip = await add_job(database, board_id, "skip", Job(published=days_before(2)))
    await add_job(database, board_id, "kept", Job(published=days_before(3)))

    await decide(database, american, apply, "apply")
    await decide(database, american, skip, "skip")

    mine = await read(database, american)
    theirs = await read(database, other)
    assert (titles(mine), mine.total) == (["kept"], 1)
    assert (titles(theirs), theirs.total) == (["apply", "skip", "kept"], 3)


async def test_a_job_applied_to_stays_away_even_when_it_opens_again(
    database: Database, american: UUID, board_id: UUID
) -> None:
    job_id, stopped = [await add_job(database, board_id, title) for title in ("sent", "stopped")]
    await decide(database, american, job_id, "apply")
    async with database.unit_of_work() as session:
        session.add(
            SubmissionRecord(
                account_id=american, posting_id=job_id, state="sent", begun_at=func.now(), sent={}
            )
        )
        session.add(
            SubmissionRecord(account_id=american, posting_id=stopped, state="stopped", stop={})
        )
        await session.execute(update(JobPostingRecord).values(reopened_at=func.now()))

    assert titles(await read(database, american)) == ["stopped"]


async def test_newest_first_by_publication_or_else_first_sight(
    database: Database, american: UUID, board_id: UUID
) -> None:
    await add_job(database, board_id, "published long ago", Job(published=days_before(30)))
    await add_job(database, board_id, "no moment", Job(seen=days_before(5)))
    await add_job(database, board_id, "published lately", Job(published=days_before(1)))
    await add_job(
        database,
        board_id,
        "dated next year",
        Job(seen=days_before(10), published=days_before(-365)),
    )
    await add_job(
        database,
        board_id,
        "published again since first sight",
        Job(seen=days_before(30), last_seen=SEEN, published=days_before(2)),
    )
    await add_job(
        database,
        board_id,
        "dated the last day",
        Job(seen=days_before(20), published=datetime.max.replace(tzinfo=UTC)),
    )

    page = await read(database, american)

    assert [(shown.job.title, shown.job.published_at) for shown in page.jobs] == [
        ("published lately", days_before(1)),
        ("published again since first sight", days_before(2)),
        ("no moment", None),
        ("dated next year", None),
        ("dated the last day", None),
        ("published long ago", days_before(30)),
    ]


@pytest.mark.usefixtures("pages_of_two")
@pytest.mark.parametrize("count", [4, 7])
async def test_paging_gives_every_job_once_in_order_even_with_equal_moments(
    database: Database, american: UUID, board_id: UUID, count: int
) -> None:
    moment = SEEN - timedelta(microseconds=1)
    ids = [UUID(int=number + 1) for number in range(count)]
    for number, job_id in enumerate(ids):
        await add_job(
            database,
            board_id,
            str(number),
            Job(job_id=job_id, published=None if number % 2 else moment, seen=moment),
        )

    pages = await read_pages(database, american)

    assert [len(page.jobs) for page in pages] == [2] * (count // 2) + [1] * (count % 2)
    assert {page.total for page in pages} == {count}
    assert [shown.job.id for page in pages for shown in page.jobs] == ids[::-1]


@pytest.mark.usefixtures("pages_of_two")
async def test_changes_between_pages_repeat_nothing(
    database: Database, american: UUID, board_id: UUID
) -> None:
    jobs = {
        number: await add_job(database, board_id, str(number), Job(published=days_before(number)))
        for number in range(1, 7)
    }
    first = await read(database, american)
    assert titles(first) == ["1", "2"]

    await decide(database, american, jobs[2], "skip")
    await decide(database, american, jobs[3], "apply")
    async with database.unit_of_work() as session:
        await session.execute(
            update(JobPostingRecord).where(JobPostingRecord.id == jobs[4]).values(closed_at=SEEN)
        )
    await add_job(database, board_id, "new at the top", Job(published=SEEN))
    await add_job(database, board_id, "new but old", Job(published=days_before(8)))

    second = await read(database, american, first.next_cursor)
    third = await read(database, american, second.next_cursor)

    assert (titles(second), titles(third)) == (["5", "6"], ["new but old"])
    assert (second.total, third.next_cursor) == (5, None)


@pytest.mark.usefixtures("pages_of_two")
async def test_a_page_after_everything_is_gone_is_empty(
    database: Database, american: UUID, board_id: UUID
) -> None:
    jobs = [await add_job(database, board_id, str(number)) for number in range(3)]
    first = await read(database, american)
    for job_id in jobs:
        await decide(database, american, job_id, "skip")

    emptied = await read(database, american, first.next_cursor)
    assert emptied == nothing_to_show(emptied.moment, emptied.profile_version)


def encoded(**content: object) -> str:
    return urlsafe_b64encode(json.dumps(content).encode()).decode()


POSITION: dict[str, object] = {
    "list_name": "all_jobs",
    "ranked_at": "2026-03-01T12:00:00Z",
    "job_id": "00000000-0000-0000-0000-000000000001",
}


@pytest.mark.parametrize(
    "cursor",
    [
        "",
        "not a cursor",
        "a+b/",
        "é",
        "abcde",
        "bm90IGpzb24=",
        "gICA",
        "A" * 100_000,
        encoded(**POSITION | {"list_name": "decided_jobs"}),
        encoded(**POSITION | {"list_name": "fitting_jobs"}),
        encoded(list_name="open_jobs", listed_at=POSITION["ranked_at"], job_id=POSITION["job_id"]),
        encoded(**{name: value for name, value in POSITION.items() if name != "list_name"}),
        encoded(**POSITION | {"account_id": str(uuid4())}),
        encoded(**POSITION | {"ranked_at": "2026-03-01T12:00:00"}),
        encoded(**POSITION | {"ranked_at": "0001-01-01T00:00:00Z"}),
        encoded(**POSITION | {"ranked_at": "9999-12-31T23:59:59-23:59"}),
        encoded(**POSITION | {"job_id": "1; DROP TABLE job_postings"}),
    ],
)
async def test_a_bad_cursor_gives_one_error(
    database: Database, american: UUID, cursor: str
) -> None:
    with pytest.raises(InvalidCursorError) as refused:
        await read(database, american, cursor)

    assert refused.value.__cause__ is None
    assert str(refused.value) == "this is not a cursor of the list of open jobs"


@pytest.mark.parametrize("listed_at", ["0001-01-02T00:00:00+00:00", "2026-03-01T12:00:00+23:59"])
async def test_a_position_in_an_unusual_zone_is_read_without_a_database_error(
    database: Database, american: UUID, board_id: UUID, listed_at: str
) -> None:
    await add_job(database, board_id, "Gardener")

    page = await read(database, american, encoded(**POSITION | {"ranked_at": listed_at}))

    assert page.total == 1


def padded_cursor(length: int) -> str:
    content = json.dumps(POSITION).ljust(length // 4 * 3)
    return urlsafe_b64encode(content.encode()).decode()


async def test_a_cursor_longer_than_the_limit_is_refused_whatever_it_holds(
    database: Database, american: UUID
) -> None:
    longest, too_long = padded_cursor(200), padded_cursor(204)

    assert (len(longest), len(too_long)) == (200, 204)
    page = await read(database, american, longest)
    assert page == nothing_to_show(page.moment, page.profile_version)
    with pytest.raises(InvalidCursorError):
        await read(database, american, too_long)


async def test_page_and_total_come_from_one_consistent_read(
    database: Database, american: UUID, board_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id = await add_job(database, board_id, "Gardener")
    listing = db_open_jobs.read_listing

    async def decide_first(
        session: AsyncSession,
        account_id: UUID,
        job_filter: JobFilter,
        *,
        after: OpenJobsPosition | None,
        limit: int,
    ) -> OpenListing:
        await decide(database, account_id, job_id, "skip")
        return await listing(session, account_id, job_filter, after=after, limit=limit)

    monkeypatch.setattr(db_open_jobs, "read_listing", decide_first)

    page = await read(database, american)

    assert (titles(page), page.total) == (["Gardener"], 1)


@pytest.mark.usefixtures("pages_of_two")
async def test_a_cursor_holds_only_a_position(
    database: Database, american: UUID, board_id: UUID
) -> None:
    for number in range(3):
        await add_job(database, board_id, str(number))

    cursor = (await read(database, american)).next_cursor

    assert cursor is not None
    assert len(cursor) <= open_jobs.CURSOR_MAX_LENGTH
    assert json.loads(urlsafe_b64decode(cursor)).keys() == POSITION.keys()


async def test_countries_must_be_chosen_and_confirmed(database: Database, account_id: UUID) -> None:
    with pytest.raises(NoMarketsChosenError):
        await read(database, account_id)

    proposal = ProposedFact(value=Markets(markets=frozenset({"us"})), evidence="Austin")
    await propose_facts(account_id, [proposal], database=database)

    with pytest.raises(NoMarketsChosenError):
        await read(database, account_id)


async def test_an_unknown_account_is_refused(database: Database) -> None:
    with pytest.raises(AccountNotFoundError):
        await read(database, uuid4())


@contextmanager
def statements_of(database: Database) -> Generator[list[str]]:
    seen: list[str] = []

    def record(connection: Connection, cursor: object, statement: str, *rest: object) -> None:
        seen.append(statement)

    event.listen(database.engine.sync_engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(database.engine.sync_engine, "before_cursor_execute", record)


async def test_the_description_is_never_loaded(
    database: Database, american: UUID, board_id: UUID
) -> None:
    await add_job(database, board_id, "Gardener")

    with statements_of(database) as statements:
        await read(database, american)
    assert any("job_postings" in statement for statement in statements)
    assert not any("description" in statement for statement in statements)


async def test_one_job_is_read_with_its_state_whatever_it_is(
    database: Database, american: UUID, board_id: UUID
) -> None:
    open_one = await add_job(database, board_id, "Open")
    skipped = await add_job(database, board_id, "Skipped")
    closed = await add_job(database, board_id, "Closed", Job(closed=True))
    elsewhere = await add_job(database, board_id, "Elsewhere", Job(markets=("india",)))
    unsure = await add_job(database, board_id, "Unsure", Job(markets=(), unplaced=True))
    await decide(database, american, skipped, "skip")

    found = [
        await read_job(american, job_id, today=TODAY, database=database)
        for job_id in (open_one, skipped, closed, elsewhere, unsure)
    ]

    assert [(item.job.title, item.state, item.job.place_unclear) for item in found] == [
        ("Open", "undecided", False),
        ("Skipped", "skipped", False),
        ("Closed", "closed", False),
        ("Elsewhere", "undecided", False),
        ("Unsure", "undecided", True),
    ]


async def test_one_job_is_refused_when_it_or_the_countries_are_missing(
    database: Database, account_id: UUID, board_id: UUID
) -> None:
    job_id = await add_job(database, board_id, "Gardener")

    with pytest.raises(NoMarketsChosenError):
        await read_job(account_id, job_id, today=TODAY, database=database)
    await choose(database, account_id, "us")
    with pytest.raises(JobNotFoundError):
        await read_job(account_id, uuid4(), today=TODAY, database=database)
    with pytest.raises(AccountNotFoundError):
        await read_job(uuid4(), job_id, today=TODAY, database=database)


def copy(
    same_job: UUID,
    place: str,
    age: int,
    *,
    markets: tuple[Market, ...] = ("us",),
    closed: bool = False,
) -> Job:
    return Job(
        same_job=same_job,
        places=(place,),
        published=days_before(age),
        markets=markets,
        closed=closed,
    )


def places(shown: ShownJob | AccountJob) -> list[tuple[tuple[str, ...], bool]]:
    return [(other.places, other.chosen) for other in shown.other_places]


async def test_a_job_posted_for_many_places_is_listed_once_with_the_others(
    database: Database, american: UUID, board_id: UUID, pages_of_two: None
) -> None:
    job = uuid4()
    boston = await add_job(database, board_id, "Gardener", copy(job, "Boston", 1))
    austin = await add_job(database, board_id, "Gardener", copy(job, "Austin", 3))
    await add_job(database, board_id, "Gardener", copy(job, "Austin", 4))
    await add_job(database, board_id, "Gardener", copy(job, "Boston", 5))
    await add_job(database, board_id, "Gardener", copy(job, "Pune", 2, markets=("india",)))
    await add_job(database, board_id, "Gardener", copy(job, "Dallas", 2, closed=True))
    await add_job(database, board_id, "Cook", Job(published=days_before(2)))
    await add_job(database, board_id, "Driver", Job(published=days_before(6)))

    first, second = await read_pages(database, american)

    assert (titles(first), titles(second)) == (["Gardener", "Cook"], ["Driver"])
    assert first.total == second.total == 3
    assert first.jobs[0].job.id == boston
    assert places(first.jobs[0]) == [(("Austin",), False)]
    assert [other.posting_id for other in first.jobs[0].other_places] == [austin]
    assert places(first.jobs[1]) == []


@pytest.mark.parametrize("action", ["apply", "skip"])
async def test_a_choice_for_one_place_takes_every_copy_off_the_list(
    database: Database, american: UUID, board_id: UUID, action: Decision
) -> None:
    job = uuid4()
    boston = await add_job(database, board_id, "Gardener", copy(job, "Boston", 1))
    await add_job(database, board_id, "Gardener", copy(job, "Austin", 3))

    await decide(database, american, boston, action)

    page = await read(database, american)
    assert (page.jobs, page.total) == ((), 0)


async def test_the_page_of_a_copy_says_which_place_was_chosen(
    database: Database, american: UUID, board_id: UUID
) -> None:
    job = uuid4()
    boston = await add_job(database, board_id, "Gardener", copy(job, "Boston", 1))
    austin = await add_job(database, board_id, "Gardener", copy(job, "Austin", 3))
    # The same place twice: the one that was chosen is the one to show.
    await add_job(database, board_id, "Gardener", copy(job, "Boston", 0))
    await decide(database, american, boston, "apply")

    chosen = await read_job(american, boston, today=TODAY, database=database)
    other = await read_job(american, austin, today=TODAY, database=database)

    assert (chosen.state, places(chosen)) == ("will_apply", [(("Austin",), False)])
    assert (other.state, places(other)) == ("undecided", [(("Boston",), True)])
    assert other.other_places[0].posting_id == boston


async def test_a_yes_to_a_copy_that_closed_leaves_the_job_to_decide_on(
    database: Database, american: UUID, board_id: UUID
) -> None:
    job = uuid4()
    boston = await add_job(database, board_id, "Gardener", copy(job, "Boston", 1))
    austin = await add_job(database, board_id, "Gardener", copy(job, "Austin", 3))
    await decide(database, american, boston, "apply")
    async with database.unit_of_work() as session:
        await session.execute(
            update(JobPostingRecord).where(JobPostingRecord.id == boston).values(closed_at=SEEN)
        )

    [shown] = (await read(database, american)).jobs

    assert (shown.job.id, places(shown)) == (austin, [])
