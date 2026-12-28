import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

import httpx2
import pytest
from sqlalchemy import delete, func, select

from applywell.clients.job_feed import BoardNotFoundError
from applywell.config import Settings
from applywell.db.accounts import AccountNotFoundError
from applywell.db.connection import Database
from applywell.db.models import AccountRecord, AddedCompanyRecord, EventRecord, JobBoardRecord
from applywell.schemas.added_companies import AddedCompany
from applywell.schemas.job_boards import JobBoardAddress
from applywell.services import added_companies
from applywell.services.added_companies import (
    TooManyCompaniesError,
    add_company,
    read_watched_companies,
    remove_company,
)
from applywell.services.board_refresh import abandon_refresh, refresh_claimed_board
from applywell.services.job_board_links import NoCompanyInLinkError
from applywell.services.job_boards import add_starter_boards
from applywell.services.starter_companies import starter_companies
from tests.conftest import add_account
from tests.job_feeds import greenhouse_job
from tests.services.test_board_refresh import claim, claimed, due, set_due
from tests.services.test_job_boards import add, answer, feed, open_ids, refresh, stored_board
from tests.services.test_open_jobs import choose
from tests.services.test_skill_matching import due_at

LINK = "https://job-boards.greenhouse.io/example-orchard"
NAME = "Example Orchard"


@pytest.fixture
async def other_id(database: Database) -> UUID:
    return await add_account(database, "other@example.com")


async def boards(database: Database) -> list[UUID]:
    async with database.unit_of_work() as session:
        return list(await session.scalars(select(JobBoardRecord.id)))


async def the_board(database: Database) -> UUID:
    [board_id] = await boards(database)
    return board_id


async def told(database: Database) -> list[UUID]:
    async with database.unit_of_work() as session:
        rows = await session.scalars(
            select(EventRecord.account_id)
            .where(EventRecord.kind == "jobs_changed")
            .order_by(EventRecord.id)
        )
        return list(rows)


class Companies:
    def __init__(self, database: Database, settings: Settings) -> None:
        self.database = database
        self.settings = settings

    async def add(self, account_id: UUID, link: str = LINK, name: str = NAME) -> str:
        return await add_company(
            account_id, link, name, database=self.database, settings=self.settings
        )

    async def remove(self, account_id: UUID, board_id: UUID) -> str:
        return await remove_company(
            account_id, board_id, database=self.database, settings=self.settings
        )

    async def shown(self, account_id: UUID) -> list[AddedCompany]:
        watched = await read_watched_companies(
            account_id, database=self.database, settings=self.settings
        )
        return list(watched.added)

    async def read(self, *numbers: int) -> None:
        board_id = await the_board(self.database)
        await refresh(self.database, self.settings, board_id, feed(*map(greenhouse_job, numbers)))


@pytest.fixture
def companies(database: Database, settings: Settings) -> Companies:
    return Companies(database, settings)


async def test_an_added_company_is_due_at_once_and_shown(
    database: Database, companies: Companies, account_id: UUID
) -> None:
    assert await companies.add(account_id) == "added"

    board_id = await the_board(database)
    assert await due(database) == [board_id]
    assert await companies.shown(account_id) == [
        AddedCompany(
            board_id=board_id,
            company=NAME,
            last_checked_at=None,
            last_succeeded_at=None,
            last_failure=None,
            open_jobs=0,
            in_countries=0,
        )
    ]


@pytest.mark.parametrize(
    "link", [LINK, f"{LINK}/jobs/42", "https://boards.greenhouse.io/Example-Orchard"]
)
async def test_a_company_is_added_once_however_its_link_is_written(
    database: Database, companies: Companies, account_id: UUID, link: str
) -> None:
    await companies.add(account_id)

    assert await companies.add(account_id, link, "Another name") == "already_added"

    [company] = await companies.shown(account_id)
    assert company.company == NAME


async def test_a_company_from_the_start_needs_no_adding(
    database: Database, companies: Companies, account_id: UUID
) -> None:
    listed = next(it for it in starter_companies() if it.address.platform == "greenhouse")
    link = f"https://job-boards.greenhouse.io/{listed.address.name}"

    assert await companies.add(account_id, link) == "already_watched"
    assert await companies.shown(account_id) == []
    assert await boards(database) == []


async def test_a_starter_company_can_be_added_where_none_are_watched_from_the_start(
    database: Database, settings: Settings, account_id: UUID
) -> None:
    alone = Companies(database, settings.model_copy(update={"starter_companies": False}))
    listed = next(it for it in starter_companies() if it.address.platform == "greenhouse")
    link = f"https://job-boards.greenhouse.io/{listed.address.name}"

    assert await alone.add(account_id, link) == "added"
    watched = await read_watched_companies(account_id, database=database, settings=alone.settings)
    assert watched.from_the_start == ()


async def test_the_companies_from_the_start_are_listed_by_name(
    database: Database, settings: Settings, account_id: UUID
) -> None:
    watched = await read_watched_companies(account_id, database=database, settings=settings)

    assert watched.added == ()
    assert set(watched.from_the_start) == {it.company for it in starter_companies()}
    assert list(watched.from_the_start) == sorted(watched.from_the_start, key=str.casefold)


async def test_a_link_without_a_company_adds_nothing(
    database: Database, companies: Companies, account_id: UUID
) -> None:
    with pytest.raises(NoCompanyInLinkError):
        await companies.add(account_id, "https://job-boards.greenhouse.io/")

    assert await boards(database) == []


async def test_only_so_many_companies_can_be_added(
    companies: Companies, account_id: UUID, other_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(added_companies, "ADDED_COMPANIES_MAX", 1)
    await companies.add(account_id)

    with pytest.raises(TooManyCompaniesError):
        await companies.add(account_id, "https://jobs.ashbyhq.com/meadow", "Meadow")

    assert await companies.add(account_id) == "already_added"
    assert await companies.add(other_id) == "added"
    assert len(await companies.shown(account_id)) == 1


async def test_pressing_twice_adds_a_company_once(
    database: Database, companies: Companies, account_id: UUID
) -> None:
    outcomes = await asyncio.gather(*(companies.add(account_id) for _ in range(5)))

    assert sorted(outcomes) == ["added", *["already_added"] * 4]
    assert len(await boards(database)) == 1


async def test_people_who_add_one_company_at_once_share_its_board(
    database: Database, companies: Companies, account_id: UUID, other_id: UUID
) -> None:
    mine, theirs = await asyncio.gather(companies.add(account_id), companies.add(other_id))

    assert (mine, theirs) == ("added", "added")
    board_id = await the_board(database)
    for person in (account_id, other_id):
        assert [it.board_id for it in await companies.shown(person)] == [board_id]


async def test_another_persons_companies_are_neither_shown_nor_removed(
    companies: Companies, database: Database, account_id: UUID, other_id: UUID
) -> None:
    await companies.add(account_id)

    assert await companies.shown(other_id) == []
    assert await companies.remove(other_id, await the_board(database)) == "gone"
    assert len(await companies.shown(account_id)) == 1


async def test_added_companies_are_counted_by_their_open_jobs(
    database: Database, companies: Companies, account_id: UUID
) -> None:
    await choose(database, account_id, "us")
    await companies.add(account_id)
    board_id = await the_board(database)
    american = greenhouse_job(2, location={"name": "Austin, TX"})
    await refresh(
        database, companies.settings, board_id, feed(greenhouse_job(1), american, greenhouse_job(3))
    )
    await refresh(database, companies.settings, board_id, feed(greenhouse_job(1), american))

    [company] = await companies.shown(account_id)
    assert (company.open_jobs, company.in_countries) == (2, 1)
    assert company.last_succeeded_at == company.last_checked_at is not None


async def test_the_added_companies_are_ordered_by_name(
    companies: Companies, account_id: UUID
) -> None:
    for name in ("willow", "Birch", "Alder"):
        await companies.add(account_id, f"https://jobs.ashbyhq.com/{name}", name)

    assert [it.company for it in await companies.shown(account_id)] == ["Alder", "Birch", "willow"]


async def test_a_company_just_added_is_read_before_the_boards_that_are_overdue(
    database: Database, companies: Companies, account_id: UUID
) -> None:
    overdue = await add(database, JobBoardAddress(platform="ashby", name="overdue"))
    await set_due(database, overdue, timedelta(hours=-5))
    await companies.add(account_id)
    [added] = [it.board_id for it in await companies.shown(account_id)]

    assert await due(database, limit=1) == [added]

    await refresh(database, companies.settings, added, feed(greenhouse_job(1)))
    assert await due(database, limit=1) == [overdue]


async def test_removing_a_company_closes_its_jobs_and_ends_its_reading(
    database: Database, companies: Companies, account_id: UUID
) -> None:
    await companies.add(account_id)
    await companies.read(1, 2)
    board_id = await the_board(database)
    await set_due(database, board_id, timedelta(minutes=-1))
    before = await due_at(database, account_id)

    assert await companies.remove(account_id, board_id) == "removed"

    assert await companies.shown(account_id) == []
    assert await open_ids(database) == set()
    assert await due(database) == []
    assert await claim(database, board_id) is None
    after = await due_at(database, account_id)
    assert before is not None
    assert after is not None
    assert after < before, "the matches wait as long as after an ordinary reading"
    assert await companies.remove(account_id, board_id) == "gone"


async def test_a_company_that_was_never_read_leaves_nothing_behind(
    database: Database, companies: Companies, account_id: UUID
) -> None:
    await companies.add(account_id)

    assert await companies.remove(account_id, await the_board(database)) == "removed"

    assert await boards(database) == []


async def test_a_company_stays_watched_while_someone_else_wants_it(
    database: Database, companies: Companies, account_id: UUID, other_id: UUID
) -> None:
    await companies.add(account_id)
    await companies.add(other_id)
    await companies.read(1)
    board_id = await the_board(database)

    assert await companies.remove(account_id, board_id) == "watched_for_others"
    assert await open_ids(database) == {"1"}

    assert await companies.remove(other_id, board_id) == "removed"
    assert await open_ids(database) == set()


async def test_the_last_two_who_leave_at_once_end_the_watching(
    database: Database, companies: Companies, account_id: UUID, other_id: UUID
) -> None:
    await companies.add(account_id)
    await companies.add(other_id)
    await companies.read(1)
    board_id = await the_board(database)

    outcomes = await asyncio.gather(
        companies.remove(account_id, board_id), companies.remove(other_id, board_id)
    )

    assert sorted(outcomes) == ["removed", "watched_for_others"]
    assert await open_ids(database) == set()


async def test_a_company_that_joined_the_starting_list_stays_watched(
    database: Database, settings: Settings, account_id: UUID
) -> None:
    alone = Companies(database, settings.model_copy(update={"starter_companies": False}))
    listed = next(it for it in starter_companies() if it.address.platform == "greenhouse")
    await alone.add(account_id, f"https://job-boards.greenhouse.io/{listed.address.name}")
    board_id = await the_board(database)

    outcome = await Companies(database, settings).remove(account_id, board_id)

    assert outcome == "watched_for_others"
    assert (await stored_board(database, board_id)).watched


async def test_adding_a_removed_company_again_opens_its_jobs(
    database: Database, companies: Companies, account_id: UUID
) -> None:
    await companies.add(account_id)
    await companies.read(1)
    board_id = await the_board(database)
    await refused(database, companies.settings, board_id)
    await companies.remove(account_id, board_id)

    assert await companies.add(account_id) == "added"

    [company] = await companies.shown(account_id)
    assert (company.board_id, company.last_checked_at, company.last_failure) == (
        board_id,
        None,
        None,
    )
    assert await due(database) == [board_id]
    await companies.read(1)
    assert await open_ids(database) == {"1"}


async def test_adding_a_company_that_is_read_already_does_not_read_it_again_early(
    database: Database, companies: Companies, account_id: UUID, other_id: UUID
) -> None:
    await companies.add(account_id)
    await companies.read(1)
    board_id = await the_board(database)
    await set_due(database, board_id, timedelta(hours=1))
    before = await stored_board(database, board_id)

    await companies.add(other_id, name="Another name")

    after = await stored_board(database, board_id)
    assert (after.company, after.next_refresh_at, after.last_checked_at) == (
        NAME,
        before.next_refresh_at,
        before.last_checked_at,
    )


@pytest.mark.parametrize("read_before", [True, False], ids=["read before", "never read"])
async def test_a_reading_that_ends_after_the_removal_opens_nothing(
    database: Database, companies: Companies, account_id: UUID, read_before: bool
) -> None:
    await companies.add(account_id)
    if read_before:
        await companies.read(1)
    board_id = await the_board(database)
    await set_due(database, board_id, timedelta(minutes=-1))
    taken = await claimed(database, board_id)

    async def removed_meanwhile(request: httpx2.Request) -> httpx2.Response:
        await companies.remove(account_id, board_id)
        return feed(greenhouse_job(1), greenhouse_job(2))(request)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(removed_meanwhile)) as http:
        await refresh_claimed_board(
            taken, database=database, http=http, settings=companies.settings
        )

    assert await open_ids(database) == set()
    assert await due(database) == []


async def refused(database: Database, settings: Settings, board_id: UUID) -> None:
    with pytest.raises(BoardNotFoundError):
        await refresh(database, settings, board_id, answer(404))


async def test_everyone_who_added_a_company_is_told_of_each_reading(
    database: Database, companies: Companies, account_id: UUID, other_id: UUID
) -> None:
    await add_account(database, "third@example.com")
    await companies.add(account_id)
    await companies.add(other_id)
    board_id = await the_board(database)
    both = sorted((account_id, other_id))

    await companies.read(1)
    assert await told(database) == both

    await refused(database, companies.settings, board_id)
    assert await told(database) == both * 2
    assert [it.last_failure for it in await companies.shown(other_id)] == ["board_not_found"]


async def test_an_abandoned_reading_is_told_too(
    database: Database, companies: Companies, account_id: UUID
) -> None:
    await companies.add(account_id)
    taken = await claimed(database, await the_board(database))

    await abandon_refresh(taken, "read_timed_out", database=database, settings=companies.settings)

    assert await told(database) == [account_id]


async def test_a_company_from_the_start_tells_nobody(
    database: Database, companies: Companies, account_id: UUID
) -> None:
    await refresh(database, companies.settings, await add(database), feed(greenhouse_job(1)))

    assert await told(database) == []


async def test_a_deleted_account_leaves_no_wish_behind(
    database: Database, companies: Companies, account_id: UUID
) -> None:
    await companies.add(account_id)
    async with database.unit_of_work() as session:
        await session.execute(delete(AccountRecord).where(AccountRecord.id == account_id))

    async with database.unit_of_work() as session:
        assert await session.scalar(select(func.count()).select_from(AddedCompanyRecord)) == 0
    await companies.read(1)
    assert await told(database) == []


async def test_an_unknown_account_is_refused(database: Database, companies: Companies) -> None:
    nobody = uuid4()
    with pytest.raises(AccountNotFoundError):
        await companies.add(nobody)
    with pytest.raises(AccountNotFoundError):
        await companies.remove(nobody, uuid4())
    with pytest.raises(AccountNotFoundError):
        await companies.shown(nobody)
    assert await boards(database) == []


async def test_a_company_that_moves_to_the_starting_list_is_watched_again(
    database: Database, settings: Settings, account_id: UUID
) -> None:
    alone = Companies(database, settings.model_copy(update={"starter_companies": False}))
    listed = next(it for it in starter_companies() if it.address.platform == "greenhouse")
    await alone.add(account_id, f"https://job-boards.greenhouse.io/{listed.address.name}")
    await alone.read(1)
    board_id = await the_board(database)
    await alone.remove(account_id, board_id)

    await add_starter_boards(database=database, settings=settings)

    assert (await stored_board(database, board_id)).watched
    assert await add_starter_boards(database=database, settings=settings) == 0
