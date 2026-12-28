import asyncio
from collections.abc import Mapping
from uuid import UUID

import httpx2
import pytest
from pydantic import JsonValue
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.job_postings import save_listing
from applywell.db.models import JobPostingRecord
from applywell.schemas.job_boards import (
    BoardRead,
    JobBoardAddress,
    ReadListing,
    RefreshSummary,
)
from applywell.services import job_boards
from applywell.services.job_boards import refresh_job_board
from tests.conftest import eventually, is_blocked_on_a_lock
from tests.job_boards import add_job_board
from tests.job_feeds import greenhouse_job
from tests.services.test_same_job import text


@pytest.fixture
async def board_id(database: Database) -> UUID:
    address = JobBoardAddress(platform="greenhouse", name="example-orchard")
    async with database.unit_of_work() as session:
        return (await add_job_board(session, address)).id


def job(
    number: int, description: str | None = None, *, title: str = "Gardener", **changes: JsonValue
) -> dict[str, JsonValue]:
    said = description or f"{text('orchard')} Based in town{number}."
    return greenhouse_job(number, title=title, content=said, **changes)


async def refresh(
    database: Database, settings: Settings, board_id: UUID, *jobs: dict[str, JsonValue]
) -> None:
    transport = httpx2.MockTransport(lambda request: httpx2.Response(200, json={"jobs": jobs}))
    async with httpx2.AsyncClient(transport=transport) as http:
        await refresh_job_board(board_id, database=database, http=http, settings=settings)


async def job_ids(database: Database) -> dict[int, UUID]:
    async with database.unit_of_work() as session:
        rows = await session.execute(
            select(JobPostingRecord.external_id, JobPostingRecord.same_job_id)
        )
        return {int(row.external_id): row.same_job_id for row in rows}


async def test_copies_share_an_id_and_different_jobs_have_their_own(
    database: Database, settings: Settings, board_id: UUID
) -> None:
    await refresh(
        database,
        settings,
        board_id,
        *(job(number) for number in range(10)),
        job(10, text("payments"), title="Product Manager"),
        job(11, text("search"), title="Product Manager"),
        job(12, title="Engineer II"),
        job(13, title="Engineer III"),
    )

    ids = await job_ids(database)

    assert len({ids[number] for number in range(10)}) == 1
    assert len(set(ids.values())) == 5


async def test_the_years_a_posting_asks_for_tell_jobs_apart(
    database: Database, settings: Settings, board_id: UUID
) -> None:
    three, five = (f"{text('orchard')}. You need {years} years of experience." for years in (3, 5))

    await refresh(database, settings, board_id, job(1, three), job(2, five), job(3, three))

    ids = await job_ids(database)
    assert ids[1] == ids[3] != ids[2]


async def test_a_refresh_with_nothing_changed_writes_no_id(
    database: Database, settings: Settings, board_id: UUID
) -> None:
    jobs = [job(1), job(2), job(3, text("tractors"))]
    await refresh(database, settings, board_id, *jobs)
    before = await job_ids(database)
    statements: list[str] = []

    def keep(*arguments: object) -> None:
        statements.append(str(arguments[2]))

    event.listen(database.engine.sync_engine, "before_cursor_execute", keep)
    try:
        await refresh(database, settings, board_id, *reversed(jobs))
    finally:
        event.remove(database.engine.sync_engine, "before_cursor_execute", keep)

    assert any("UPDATE job_postings SET" in statement for statement in statements)
    assert not any("SET same_job_id" in statement for statement in statements)
    assert await job_ids(database) == before


async def test_ids_stay_through_a_new_copy_a_closing_and_a_rewritten_copy(
    database: Database, settings: Settings, board_id: UUID
) -> None:
    await refresh(database, settings, board_id, job(1), job(2), job(3))
    shared = (await job_ids(database))[1]

    await refresh(database, settings, board_id, job(4), job(3), job(2), job(1))
    assert await job_ids(database) == dict.fromkeys((1, 2, 3, 4), shared)

    await refresh(database, settings, board_id, job(4), job(3), job(2))
    assert await job_ids(database) == dict.fromkeys((1, 2, 3, 4), shared)

    await refresh(database, settings, board_id, job(4), job(3, text("tractors")), job(2))
    ids = await job_ids(database)
    assert [ids[number] for number in (1, 2, 4)] == [shared] * 3
    assert ids[3] != shared

    await refresh(database, settings, board_id, job(5), job(4), job(3, text("tractors")), job(2))
    assert (await job_ids(database))[5] == shared


async def test_a_first_copy_that_is_rewritten_leaves_the_id_to_the_unchanged_one(
    database: Database, settings: Settings, board_id: UUID
) -> None:
    await refresh(database, settings, board_id, job(1), job(2))
    shared = (await job_ids(database))[1]

    await refresh(database, settings, board_id, job(1, text("tractors")), job(2))

    ids = await job_ids(database)
    assert ids[2] == shared
    assert ids[1] != shared


async def test_a_replacement_takes_the_id_of_the_posting_that_closes_in_the_same_read(
    database: Database, settings: Settings, board_id: UUID
) -> None:
    await refresh(database, settings, board_id, job(1))

    await refresh(database, settings, board_id, job(2))

    ids = await job_ids(database)
    assert ids[1] == ids[2]


async def test_a_job_that_comes_back_after_it_closed_is_a_new_one(
    database: Database, settings: Settings, board_id: UUID
) -> None:
    await refresh(database, settings, board_id, job(1), job(2))
    await refresh(database, settings, board_id)

    await refresh(database, settings, board_id, job(3))

    ids = await job_ids(database)
    assert ids[3] != ids[1] == ids[2]

    await refresh(database, settings, board_id, job(3), job(1))
    assert (await job_ids(database))[1] == ids[1]


async def test_a_rejected_posting_keeps_its_id_and_its_copies_find_it(
    database: Database, settings: Settings, board_id: UUID
) -> None:
    await refresh(database, settings, board_id, job(1))
    first = (await job_ids(database))[1]

    await refresh(database, settings, board_id, job(1, absolute_url="http://no"), job(2))

    assert await job_ids(database) == {1: first, 2: first}


async def test_a_new_title_moves_a_posting_to_the_group_of_that_title(
    database: Database, settings: Settings, board_id: UUID
) -> None:
    jobs = [job(1), job(2), job(3, title="Head Gardener")]
    await refresh(database, settings, board_id, *jobs)
    before = await job_ids(database)

    await refresh(database, settings, board_id, job(1), job(2, title="Head Gardener"), jobs[2])

    ids = await job_ids(database)
    assert (ids[1], ids[3]) == (before[1], before[3])
    assert ids[2] == before[3]


async def test_the_same_text_on_two_boards_is_two_jobs(
    database: Database, settings: Settings, board_id: UUID
) -> None:
    address = JobBoardAddress(platform="greenhouse", name="example-forge")
    async with database.unit_of_work() as session:
        other = (await add_job_board(session, address)).id

    await refresh(database, settings, board_id, job(1))
    await refresh(database, settings, other, job(2))

    ids = await job_ids(database)
    assert ids[1] != ids[2]


async def test_two_refreshes_of_one_board_at_once_agree(
    database: Database,
    settings: Settings,
    board_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved, go_on = asyncio.Event(), asyncio.Event()

    async def save_and_hold(
        session: AsyncSession, read: BoardRead, listing: ReadListing, same_jobs: Mapping[str, UUID]
    ) -> RefreshSummary:
        summary = await save_listing(session, read, listing, same_jobs)
        if not saved.is_set():
            saved.set()
            await go_on.wait()
        return summary

    monkeypatch.setattr(job_boards, "save_listing", save_and_hold)
    first = asyncio.create_task(refresh(database, settings, board_id, job(1), job(2)))
    await saved.wait()
    second = asyncio.create_task(refresh(database, settings, board_id, job(1), job(2), job(3)))
    await eventually(lambda: is_blocked_on_a_lock(database))
    go_on.set()
    await first
    stored_first = await job_ids(database)
    await second

    ids = await job_ids(database)
    assert len(set(ids.values())) == 1
    assert ids[1] == stored_first[1]
