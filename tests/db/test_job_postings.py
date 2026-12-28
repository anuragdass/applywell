import asyncio
import tracemalloc
from collections.abc import Sequence
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError
from sqlalchemy import event, func, select, text, update
from sqlalchemy.engine.interfaces import DBAPICursor
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from applywell.db import job_postings
from applywell.db.connection import Database
from applywell.db.job_postings import (
    claim_board_refresh,
    due_board_ids,
    save_listing,
    start_board_read,
    store_starter_boards,
)
from applywell.db.models import JobBoardRecord, JobPostingRecord
from applywell.schemas.experience import PostingExperience
from applywell.schemas.job_boards import (
    BoardRead,
    JobBoard,
    JobBoardAddress,
    ReadListing,
    ReadPosting,
    RefreshSummary,
)
from applywell.schemas.job_places import JobPlaces
from applywell.schemas.job_traits import JobTraits
from applywell.schemas.jobs import JobPosting
from applywell.schemas.starter_companies import StarterCompany
from tests.conftest import count_blocked_on_a_lock, eventually, is_blocked_on_a_lock
from tests.job_boards import add_job_board


async def add(database: Database, address: JobBoardAddress) -> JobBoard:
    async with database.unit_of_work() as session:
        return await add_job_board(session, address)


async def start(database: Database, board: JobBoard) -> BoardRead:
    async with database.unit_of_work() as session:
        return await start_board_read(session, board.id)


async def save(database: Database, read: BoardRead, listing: ReadListing) -> RefreshSummary:
    async with database.unit_of_work() as session:
        return await save_listing(session, read, listing)


NO_YEARS = PostingExperience(state="none_stated", minimum_years=None, evidence=None)
NO_TRAITS = JobTraits()
UNREAD = JobPlaces(markets=frozenset(), has_unplaced_text=True)
IN_BOTH = JobPlaces(markets=frozenset({"us", "india"}), has_unplaced_text=False)
ELSEWHERE = JobPlaces(markets=frozenset(), has_unplaced_text=False)


def listing(
    *external_ids: str,
    description: str = "Grow things.",
    places: JobPlaces = UNREAD,
    traits: JobTraits = NO_TRAITS,
) -> ReadListing:
    return ReadListing(
        postings=tuple(
            ReadPosting(
                posting=JobPosting(
                    platform="greenhouse",
                    board="example-orchard",
                    external_id=external_id,
                    company=None,
                    title="Gardener",
                    locations=(),
                    workplace=None,
                    description=f"{external_id} {description}",
                    url=f"https://jobs.example.com/{external_id}",
                    published_at=None,
                    updated_at=None,
                ),
                places=places,
                experience=NO_YEARS,
                traits=traits,
            )
            for external_id in external_ids
        ),
        rejected=(),
    )


ORCHARD = JobBoardAddress(platform="greenhouse", name="example-orchard")


@pytest.mark.parametrize(
    "address",
    [ORCHARD, JobBoardAddress(platform="lever", name="example-orchard", region="eu")],
    ids=["no region", "region"],
)
async def test_a_board_is_stored_once(database: Database, address: JobBoardAddress) -> None:
    await add(database, address)

    with pytest.raises(IntegrityError):
        await add(database, address)


async def test_platform_region_and_name_together_tell_boards_apart(database: Database) -> None:
    addresses = [
        ORCHARD,
        JobBoardAddress(platform="ashby", name="example-orchard"),
        JobBoardAddress(platform="lever", name="example-orchard", region="eu"),
        JobBoardAddress(platform="lever", name="example-orchard", region="global"),
    ]

    boards = []
    for address in addresses:
        boards.append(await add(database, address))

    assert len({board.id for board in boards}) == len(addresses)


def test_a_board_has_the_region_of_its_platform() -> None:
    with pytest.raises(ValidationError):
        JobBoardAddress(platform="lever", name="example-orchard")
    with pytest.raises(ValidationError):
        JobBoardAddress(platform="ashby", name="example-orchard", region="eu")
    with pytest.raises(ValidationError):
        JobBoardAddress(platform="workday", name="orchard/careers", region="eu")
    with pytest.raises(ValidationError):
        JobBoardAddress(platform="lever", name="example-orchard", region="wd5")


@pytest.mark.parametrize(
    ("platform", "region", "constraint"),
    [
        ("linkedin", None, "supported_platform"),
        ("lever", "us", "region_of_the_platform"),
        ("lever", None, "region_of_the_platform"),
        ("ashby", "eu", "region_of_the_platform"),
        ("workday", None, "region_of_the_platform"),
        ("workday", "eu", "region_of_the_platform"),
    ],
)
async def test_the_database_refuses_an_impossible_board(
    database: Database, platform: str, region: str | None, constraint: str
) -> None:
    with pytest.raises(IntegrityError, match=constraint):
        async with database.unit_of_work() as session:
            await session.execute(
                text(
                    "INSERT INTO job_boards (platform, name, region) "
                    "VALUES (:platform, 'x', :region)"
                ),
                {"platform": platform, "region": region},
            )


async def test_a_save_waits_for_an_unfinished_save_of_the_same_board(database: Database) -> None:
    board = await add(database, ORCHARD)
    older = await start(database, board)
    newer = await start(database, board)

    async with database.unit_of_work() as session:
        await save_listing(session, older, listing("leaving", "staying"))
        second = asyncio.create_task(save(database, newer, listing("staying", "arriving")))
        done, _ = await asyncio.wait({second}, timeout=0.5)
        assert not done

    assert await second == RefreshSummary(new=1, closed=1, rejected=0)
    async with database.unit_of_work() as session:
        still_open = await session.scalars(
            select(JobPostingRecord.external_id).where(JobPostingRecord.closed_at.is_(None))
        )
        assert set(still_open) == {"staying", "arriving"}


async def test_an_older_save_waiting_for_a_newer_one_is_dropped(database: Database) -> None:
    board = await add(database, ORCHARD)
    older = await start(database, board)
    newer = await start(database, board)

    async with database.unit_of_work() as session:
        await save_listing(session, newer, listing("current"))
        second = asyncio.create_task(save(database, older, listing("stale")))
        done, _ = await asyncio.wait({second}, timeout=0.5)
        assert not done

    assert await second == RefreshSummary(rejected=0, superseded=True)
    async with database.unit_of_work() as session:
        assert set(await session.scalars(select(JobPostingRecord.external_id))) == {"current"}


async def test_a_very_large_board_is_saved_in_bounded_memory(database: Database) -> None:
    board = await add(database, ORCHARD)
    large = listing(*(str(number) for number in range(20_000)), description="x" * 1000)
    read = await start(database, board)

    tracemalloc.start()
    try:
        first = await save(database, read, large)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    again = await save(database, await start(database, board), large)
    emptied = await save(database, await start(database, board), listing())

    assert first == RefreshSummary(new=20_000, rejected=0)
    assert again == RefreshSummary(rejected=0)
    assert emptied == RefreshSummary(closed=20_000, rejected=0)
    assert peak < 20_000_000
    async with database.unit_of_work() as session:
        assert await session.scalar(select(func.count(JobPostingRecord.id))) == 20_000


async def test_missing_postings_are_closed_a_few_at_a_time(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(job_postings, "_BATCH_SIZE", 2)
    board = await add(database, ORCHARD)
    await save(database, await start(database, board), listing(*"abcde"))

    closing = await statements_writing_postings(
        database, await start(database, board), listing(), "UPDATE job_postings SET closed_at"
    )

    assert len(closing) == 3
    async with database.unit_of_work() as session:
        still_open = select(JobPostingRecord.id).where(JobPostingRecord.closed_at.is_(None))
        assert (await session.scalars(still_open)).all() == []


async def statements_writing_postings(
    database: Database,
    read: BoardRead,
    listed: ReadListing,
    beginning: str = "INSERT INTO job_postings",
) -> list[str]:
    offered: list[str] = []

    def keep(_connection: object, _cursor: object, statement: str, *_: object) -> None:
        if statement.startswith(beginning):
            offered.append(statement)

    event.listen(database.engine.sync_engine, "before_cursor_execute", keep)
    try:
        await save(database, read, listed)
    finally:
        event.remove(database.engine.sync_engine, "before_cursor_execute", keep)
    return offered


async def test_an_unchanged_posting_is_not_offered_to_the_database_again(
    database: Database,
) -> None:
    board = await add(database, ORCHARD)
    await save(database, await start(database, board), listing("1", "2"))

    offered = await statements_writing_postings(
        database, await start(database, board), listing("1", "2")
    )

    assert offered == []


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("company", "Example Orchard"),
        ("title", "Head Gardener"),
        ("locations", ("Pune",)),
        ("workplace", "remote"),
        ("description", "Prune things."),
        ("url", "https://jobs.example.com/other"),
        ("published_at", datetime(2026, 1, 2, tzinfo=UTC)),
        ("updated_at", datetime(2026, 1, 3, tzinfo=UTC)),
    ],
)
async def test_a_change_to_any_part_of_a_posting_is_saved_and_counted(
    database: Database, field: str, value: object
) -> None:
    board = await add(database, ORCHARD)
    await save(database, await start(database, board), listing("1", "2"))
    first, second = listing("1", "2").postings
    edited = JobPosting.model_validate(first.posting.model_dump() | {field: value})
    changed = ReadListing(
        postings=(first.model_copy(update={"posting": edited}), second), rejected=()
    )

    summary = await save(database, await start(database, board), changed)
    again = await save(database, await start(database, board), changed)

    assert summary == RefreshSummary(changed=1, rejected=0)
    assert again == RefreshSummary(rejected=0)


@pytest.mark.parametrize(
    "newer_text",
    ["Grow things.", "Prune things.", "Sell things."],
    ids=["back to what was stored", "what the older save wrote", "other again"],
)
async def test_a_save_that_waited_stores_its_text_over_what_was_written_meanwhile(
    database: Database, newer_text: str
) -> None:
    board = await add(database, ORCHARD)
    await save(database, await start(database, board), listing("1", description="Grow things."))
    older = await start(database, board)
    newer = await start(database, board)

    async with database.unit_of_work() as session:
        await save_listing(session, older, listing("1", description="Prune things."))
        second = asyncio.create_task(save(database, newer, listing("1", description=newer_text)))
        done, _ = await asyncio.wait({second}, timeout=0.5)
        assert not done

    summary = await second

    assert summary == RefreshSummary(changed=int(newer_text != "Prune things."), rejected=0)
    async with database.unit_of_work() as session:
        stored = await session.scalar(select(JobPostingRecord.description))
    assert stored == f"1 {newer_text}"


async def test_a_text_that_would_take_hours_to_normalize_does_not_hold_up_its_board(
    database: Database,
) -> None:
    read = await start(database, await add(database, ORCHARD))
    marks = "\u0591\u05b0" * 250_000
    ordinary = listing("1", "2")
    hostile, plain = ordinary.postings
    hostile = hostile.model_copy(
        update={"posting": hostile.posting.model_copy(update={"description": marks})}
    )

    async with asyncio.timeout(20):
        saved = await save(database, read, ReadListing(postings=(hostile, plain), rejected=()))

    assert saved.new == 2
    async with database.unit_of_work() as session:
        searched = select(JobPostingRecord.external_id).where(
            JobPostingRecord.search_vector.match("grow", postgresql_regconfig="simple")
        )
        assert list(await session.scalars(searched)) == ["2"]


def starter(company: str, address: JobBoardAddress) -> StarterCompany:
    return StarterCompany(company=company, address=address, markets=("us",))


STARTERS = (
    starter("Example Orchard", ORCHARD),
    starter(
        "Example Grove",
        JobBoardAddress(platform="lever", name="Example-Orchard", region="eu"),
    ),
    starter("Example Meadow", JobBoardAddress(platform="ashby", name="example meadow")),
)


async def store_starters(database: Database, *companies: StarterCompany) -> int:
    async with database.unit_of_work() as session:
        return await store_starter_boards(session, companies or STARTERS)


async def board_rows(database: Database) -> list[JobBoardRecord]:
    async with database.unit_of_work() as session:
        rows = await session.scalars(select(JobBoardRecord).order_by(JobBoardRecord.platform))
        return list(rows)


async def row_versions(database: Database) -> set[tuple[str, str]]:
    async with database.unit_of_work() as session:
        rows = await session.execute(text("SELECT ctid::text, xmin::text FROM job_boards"))
        return {(place, writer) for place, writer in rows}


async def test_missing_starter_boards_are_stored_with_their_names_and_due(
    database: Database,
) -> None:
    assert await store_starters(database) == 3

    rows = await board_rows(database)
    assert [(row.platform, row.region, row.name, row.company) for row in rows] == [
        ("ashby", None, "example meadow", "Example Meadow"),
        ("greenhouse", None, "example-orchard", "Example Orchard"),
        ("lever", "eu", "Example-Orchard", "Example Grove"),
    ]
    async with database.unit_of_work() as session:
        assert len(await due_board_ids(session, 10)) == 3


async def test_storing_the_same_starter_boards_again_writes_no_row(database: Database) -> None:
    await store_starters(database)
    before = await row_versions(database)

    assert await store_starters(database) == 0
    assert await row_versions(database) == before


async def test_a_stored_board_without_a_name_gets_one_and_keeps_the_rest(
    database: Database,
) -> None:
    board = await add(database, ORCHARD)
    read = await start(database, board)
    await save(database, read, listing("1"))
    async with database.unit_of_work() as session:
        claim = await claim_board_refresh(session, board.id, 300)
    assert claim is not None

    assert await store_starters(database) == 3

    rows = {row.platform: row for row in await board_rows(database)}
    kept = rows["greenhouse"]
    assert (kept.id, kept.company) == (board.id, "Example Orchard")
    assert (kept.next_refresh_at, kept.unfinished_claims) == (claim.leased_until, 1)
    assert kept.last_succeeded_at == read.started_at


async def test_a_stored_name_is_never_replaced(database: Database) -> None:
    await store_starters(database, starter("Orchard of Old", ORCHARD))

    assert await store_starters(database) == 2

    names = {row.platform: row.company for row in await board_rows(database)}
    assert names["greenhouse"] == "Orchard of Old"


async def test_a_lever_board_in_the_other_region_is_another_board(database: Database) -> None:
    elsewhere = JobBoardAddress(platform="lever", name="Example-Orchard", region="global")
    await store_starters(database, starter("Example Elsewhere", elsewhere))

    assert await store_starters(database) == 3

    rows = await board_rows(database)
    assert {(row.region, row.company) for row in rows if row.platform == "lever"} == {
        ("global", "Example Elsewhere"),
        ("eu", "Example Grove"),
    }


async def test_complete_boards_are_not_locked_by_storing_them_again(database: Database) -> None:
    await store_starters(database)

    async with database.unit_of_work() as session:
        await session.execute(select(JobBoardRecord).with_for_update())
        async with asyncio.timeout(5):
            assert await store_starters(database) == 0


async def test_two_stores_at_once_leave_each_board_once(database: Database) -> None:
    async with database.unit_of_work() as session:
        assert await store_starter_boards(session, STARTERS) == 3
        second = asyncio.create_task(store_starters(database, *reversed(STARTERS)))
        await eventually(lambda: is_blocked_on_a_lock(database))

    assert await second == 0
    assert len(await board_rows(database)) == 3


async def store_by_nested_loop(database: Database, companies: Sequence[StarterCompany]) -> int:
    async with database.unit_of_work() as session:
        # Only this plan hands the rows to the insert in the order the caller listed them.
        await session.execute(text("SET LOCAL enable_hashjoin = off"))
        await session.execute(text("SET LOCAL enable_mergejoin = off"))
        return await store_starter_boards(session, companies)


async def test_two_stores_given_opposite_orders_do_not_deadlock(database: Database) -> None:
    by_identity = (STARTERS[2], STARTERS[0], STARTERS[1])

    async def both_blocked() -> bool:
        return await count_blocked_on_a_lock(database) == 2

    async with AsyncSession(database.engine) as session:
        await add_job_board(session, ORCHARD)
        stores = [
            asyncio.create_task(store_by_nested_loop(database, companies))
            for companies in (by_identity, by_identity[::-1])
        ]
        await eventually(both_blocked)
        await session.rollback()

    assert sorted(await asyncio.gather(*stores)) == [0, 3]


async def test_a_board_cannot_have_an_empty_name(database: Database) -> None:
    await add(database, ORCHARD)

    with pytest.raises(IntegrityError, match="company_named"):
        async with database.unit_of_work() as session:
            await session.execute(update(JobBoardRecord).values(company=""))


async def stored_places(database: Database) -> dict[str, tuple[list[str], bool]]:
    async with database.unit_of_work() as session:
        records = await session.scalars(select(JobPostingRecord))
        return {it.external_id: (it.markets, it.has_unplaced_text) for it in records}


async def test_the_places_of_each_posting_are_stored(database: Database) -> None:
    board = await add(database, ORCHARD)
    first = listing("both", places=IN_BOTH)
    second = listing("elsewhere", places=ELSEWHERE)
    together = ReadListing(postings=first.postings + second.postings, rejected=())

    await save(database, await start(database, board), together)

    assert await stored_places(database) == {
        "both": (["india", "us"], False),
        "elsewhere": ([], False),
    }


async def test_other_places_for_the_same_content_are_written_but_not_counted(
    database: Database,
) -> None:
    board = await add(database, ORCHARD)
    await save(database, await start(database, board), listing("1", "2", places=ELSEWHERE))

    for places, stored in (
        (IN_BOTH, (["india", "us"], False)),
        (UNREAD, ([], True)),
        (ELSEWHERE, ([], False)),
    ):
        summary = await save(
            database, await start(database, board), listing("1", "2", places=places)
        )

        assert summary == RefreshSummary(rejected=0)
        assert await stored_places(database) == {"1": stored, "2": stored}


async def test_new_content_with_new_places_counts_once_as_changed(database: Database) -> None:
    board = await add(database, ORCHARD)
    await save(database, await start(database, board), listing("1", places=ELSEWHERE))

    summary = await save(
        database,
        await start(database, board),
        listing("1", description="Moved.", places=IN_BOTH),
    )

    assert summary == RefreshSummary(changed=1, rejected=0)
    assert await stored_places(database) == {"1": (["india", "us"], False)}


async def test_a_row_written_without_places_is_unclear_until_the_next_save(
    database: Database,
) -> None:
    board = await add(database, ORCHARD)
    async with database.unit_of_work() as session:
        await session.execute(
            text(
                "INSERT INTO job_postings (board_id, external_id, title, locations, "
                "description, url, first_seen_at, last_seen_at) VALUES (:board, '1', "
                "'Gardener', '{}', '1 Grow things.', 'https://jobs.example.com/1', "
                "'2026-01-01', '2026-01-01')"
            ),
            {"board": board.id},
        )
    assert await stored_places(database) == {"1": ([], True)}

    summary = await save(database, await start(database, board), listing("1", places=IN_BOTH))

    assert summary == RefreshSummary(rejected=0)
    assert await stored_places(database) == {"1": (["india", "us"], False)}


@pytest.mark.parametrize("markets", ["{uk}", "{us,uk}", "{NULL}"])
async def test_the_database_refuses_an_unknown_market(database: Database, markets: str) -> None:
    board = await add(database, ORCHARD)
    await save(database, await start(database, board), listing("1"))

    with pytest.raises(IntegrityError, match="known_markets"):
        async with database.unit_of_work() as session:
            await session.execute(
                text("UPDATE job_postings SET markets = CAST(:markets AS text[])"),
                {"markets": markets},
            )


type StoredTraits = tuple[list[str], list[str], list[str] | None]
SENIOR_IN_PUNE = JobTraits(levels=("senior",), workplaces=("hybrid", "onsite"), cities=("Pune",))
STORED_SENIOR_IN_PUNE: StoredTraits = (["senior"], ["hybrid", "onsite"], ["Pune"])


async def stored_traits(database: Database) -> dict[str, StoredTraits]:
    async with database.unit_of_work() as session:
        records = await session.scalars(select(JobPostingRecord))
        return {
            it.external_id: (it.stated_levels, it.stated_workplaces, it.stated_cities)
            for it in records
        }


async def test_other_traits_for_the_same_content_are_written_but_not_counted(
    database: Database,
) -> None:
    board = await add(database, ORCHARD)
    kept = listing("kept", traits=SENIOR_IN_PUNE)

    for traits, stored in (
        (SENIOR_IN_PUNE, STORED_SENIOR_IN_PUNE),
        (JobTraits(), ([], [], None)),
        (JobTraits(levels=("mid",), cities=("Pune", "Mumbai")), (["mid"], [], ["Pune", "Mumbai"])),
    ):
        together = ReadListing(
            postings=kept.postings + listing("1", traits=traits).postings, rejected=()
        )
        await save(database, await start(database, board), together)

        assert await stored_traits(database) == {"kept": STORED_SENIOR_IN_PUNE, "1": stored}

    summary = await save(database, await start(database, board), kept)
    assert summary == RefreshSummary(closed=1, rejected=0)


async def test_correcting_traits_leaves_the_same_id_on_another_board_alone(
    database: Database,
) -> None:
    first = await add(database, ORCHARD)
    second = await add(database, JobBoardAddress(platform="ashby", name="example-orchard"))
    for board in (first, second):
        await save(database, await start(database, board), listing("1"))

    await save(database, await start(database, second), listing("1", traits=SENIOR_IN_PUNE))

    async with database.unit_of_work() as session:
        records = await session.scalars(select(JobPostingRecord))
        assert {it.board_id: it.stated_levels for it in records} == {
            first.id: [],
            second.id: ["senior"],
        }


@pytest.mark.parametrize(
    ("trait", "values"),
    [
        (JobPostingRecord.stated_levels, ["boss"]),
        (JobPostingRecord.stated_workplaces, ["remote", "moon"]),
    ],
    ids=["level", "workplace"],
)
async def test_the_database_refuses_an_unknown_trait(
    database: Database, trait: InstrumentedAttribute[list[str]], values: list[str]
) -> None:
    board = await add(database, ORCHARD)
    await save(database, await start(database, board), listing("1"))

    with pytest.raises(IntegrityError, match=f"known_{trait.key}"):
        async with database.unit_of_work() as session:
            await session.execute(update(JobPostingRecord).values({trait.key: values}))


async def rows_written_to_places(
    database: Database, read: BoardRead, listing_with_readings: ReadListing
) -> int:
    written: list[int] = []

    def count(_connection: object, cursor: DBAPICursor, statement: str, *_: object) -> None:
        if statement.startswith("UPDATE job_postings SET markets"):
            written.append(cursor.rowcount)

    event.listen(database.engine.sync_engine, "after_cursor_execute", count)
    try:
        await save(database, read, listing_with_readings)
    finally:
        event.remove(database.engine.sync_engine, "after_cursor_execute", count)
    assert written
    return sum(written)


async def test_only_postings_whose_places_differ_have_them_written_again(
    database: Database,
) -> None:
    board = await add(database, ORCHARD)
    await save(database, await start(database, board), listing("1", "2", places=IN_BOTH))

    same = listing("1", "2", places=IN_BOTH)
    other = listing("1", "2", places=ELSEWHERE)

    assert await rows_written_to_places(database, await start(database, board), same) == 0
    assert await rows_written_to_places(database, await start(database, board), other) == 2


async def test_correcting_places_leaves_the_same_id_on_another_board_alone(
    database: Database,
) -> None:
    first = await add(database, ORCHARD)
    second = await add(database, JobBoardAddress(platform="ashby", name="example-orchard"))
    await save(database, await start(database, first), listing("1", places=ELSEWHERE))
    await save(database, await start(database, second), listing("1", places=UNREAD))

    await save(database, await start(database, second), listing("1", places=IN_BOTH))

    async with database.unit_of_work() as session:
        records = await session.scalars(select(JobPostingRecord))
        places = {it.board_id: (it.markets, it.has_unplaced_text) for it in records}
    assert places == {first.id: ([], False), second.id: (["india", "us"], False)}


DECIDED = PostingExperience(state="decided", minimum_years=2.5, evidence="2.5 years of pruning")
MORE_YEARS = PostingExperience(state="decided", minimum_years=4, evidence="2.5 years of pruning")
OTHER_WORDS = PostingExperience(state="decided", minimum_years=4, evidence="4 years of pruning")
UNCLEAR = PostingExperience(state="unclear", minimum_years=None, evidence=None)


def asking(experience: PostingExperience, *external_ids: str) -> ReadListing:
    return ReadListing(
        postings=tuple(
            it.model_copy(update={"experience": experience})
            for it in listing(*external_ids).postings
        ),
        rejected=(),
    )


async def stored_experience(database: Database) -> dict[str, tuple[str, float | None, str | None]]:
    async with database.unit_of_work() as session:
        records = await session.scalars(select(JobPostingRecord))
        return {
            it.external_id: (
                it.experience_state,
                it.experience_minimum_years,
                it.experience_evidence,
            )
            for it in records
        }


async def rows_written_to_experience(
    database: Database, read: BoardRead, listing_with_readings: ReadListing
) -> int:
    written: list[int] = []

    def count(_connection: object, cursor: DBAPICursor, statement: str, *_: object) -> None:
        if statement.startswith("UPDATE job_postings SET experience_state"):
            written.append(cursor.rowcount)

    event.listen(database.engine.sync_engine, "after_cursor_execute", count)
    try:
        summary = await save(database, read, listing_with_readings)
    finally:
        event.remove(database.engine.sync_engine, "after_cursor_execute", count)
    assert summary == RefreshSummary(rejected=0)
    assert written
    return sum(written)


async def test_another_reading_of_the_same_content_is_written_but_not_counted(
    database: Database,
) -> None:
    board = await add(database, ORCHARD)
    await save(database, await start(database, board), asking(DECIDED, "1", "2"))

    for experience, stored, rows in (
        (DECIDED, ("decided", 2.5, "2.5 years of pruning"), 0),
        (MORE_YEARS, ("decided", 4, "2.5 years of pruning"), 2),
        (OTHER_WORDS, ("decided", 4, "4 years of pruning"), 2),
        (UNCLEAR, ("unclear", None, None), 2),
        (UNCLEAR, ("unclear", None, None), 0),
        (NO_YEARS, ("none_stated", None, None), 2),
        (DECIDED, ("decided", 2.5, "2.5 years of pruning"), 2),
    ):
        read = await start(database, board)

        written = await rows_written_to_experience(database, read, asking(experience, "1", "2"))

        assert written == rows
        assert await stored_experience(database) == {"1": stored, "2": stored}


async def test_each_posting_keeps_its_own_reading_beside_the_same_id_on_another_board(
    database: Database,
) -> None:
    first = await add(database, ORCHARD)
    second = await add(database, JobBoardAddress(platform="ashby", name="example-orchard"))
    await save(database, await start(database, first), asking(UNCLEAR, "1"))
    await save(database, await start(database, second), asking(UNCLEAR, "1", "2"))
    together = ReadListing(
        postings=asking(DECIDED, "1").postings + asking(NO_YEARS, "2").postings, rejected=()
    )

    await save(database, await start(database, second), together)

    async with database.unit_of_work() as session:
        records = await session.scalars(select(JobPostingRecord))
        states = {(it.board_id, it.external_id): it.experience_state for it in records}
    assert states == {
        (first.id, "1"): "unclear",
        (second.id, "1"): "decided",
        (second.id, "2"): "none_stated",
    }


@pytest.mark.parametrize(
    ("state", "years", "evidence", "constraint"),
    [
        ("guessed", None, None, "known_experience_state"),
        ("decided", None, "5 years", "experience_years_when_decided"),
        ("unread", 5, None, "experience_years_when_decided"),
        ("decided", 5, None, "experience_evidence_when_decided"),
        ("unclear", None, "5 years", "experience_evidence_when_decided"),
        ("decided", -1, "5 years", "experience_years_from_0_to_50"),
        ("decided", 51, "51 years", "experience_years_from_0_to_50"),
        ("decided", float("nan"), "5 years", "experience_years_from_0_to_50"),
    ],
)
async def test_the_database_refuses_an_impossible_reading(
    database: Database, state: str, years: float | None, evidence: str | None, constraint: str
) -> None:
    board = await add(database, ORCHARD)
    await save(database, await start(database, board), listing("1"))

    with pytest.raises(IntegrityError, match=constraint):
        async with database.unit_of_work() as session:
            await session.execute(
                update(JobPostingRecord).values(
                    experience_state=state,
                    experience_minimum_years=years,
                    experience_evidence=evidence,
                )
            )


@pytest.mark.parametrize(
    ("state", "years", "evidence"),
    [("decided", None, "5 years"), ("decided", 5, None), ("unclear", 5, "5 years")],
)
def test_a_reading_has_a_figure_and_its_words_exactly_when_decided(
    state: str, years: float | None, evidence: str | None
) -> None:
    with pytest.raises(ValidationError):
        PostingExperience.model_validate(
            {"state": state, "minimum_years": years, "evidence": evidence}
        )
