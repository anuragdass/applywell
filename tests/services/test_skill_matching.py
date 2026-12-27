import asyncio
import random
from datetime import datetime, timedelta
from functools import partial
from typing import NamedTuple
from uuid import UUID

import httpx2
import pytest
from pydantic import JsonValue
from sqlalchemy import Select, String, delete, func, literal_column, select, update

from applywell.config import Settings
from applywell.db import skill_matches
from applywell.db.connection import Database
from applywell.db.models import (
    AccountRecord,
    JobPostingRecord,
    ProfileFactRecord,
    SkillMatchRecord,
    SkillMatchSkillRecord,
    SkillMatchStateRecord,
)
from applywell.db.profile_facts import add_proposed_facts
from applywell.schemas.career import Certification, Skill
from applywell.schemas.job_boards import RefreshSummary
from applywell.schemas.profile import ProposedFact
from applywell.schemas.skills import AccountSkills, SkillMatchingClaim
from applywell.services import skill_matching
from applywell.services.career_facts import confirm_certain_facts
from applywell.services.job_boards import add_job_board_from_link, refresh_job_board
from applywell.services.profile import add_facts, confirm_fact, remove_fact, save_user_fact
from applywell.services.skill_matching import (
    find_skill_matches,
    give_up_if_interrupted,
    match_claimed_skills,
)
from tests.conftest import (
    add_account,
    database_time,
    delete_account,
    eventually,
    is_blocked_on_a_lock,
)
from tests.job_feeds import greenhouse_job
from tests.services.test_open_jobs import add_board
from tests.services.test_skill_search import post

LEASE_SECONDS = 60
GATHER = timedelta(seconds=300)
LINK = "https://job-boards.greenhouse.io/example-orchard"
FIRST = greenhouse_job(1, content="Python scripts.")
SECOND = greenhouse_job(2, content="Espalier pruning.")


@pytest.fixture
async def board_id(database: Database) -> UUID:
    return await add_board(database, "example-orchard", "Example Orchard")


async def add_skills(database: Database, account_id: UUID, *names: str) -> list[UUID]:
    values = [Skill(name=name) for name in names]
    added = await add_facts(account_id, values, since=None, database=database)
    return [fact.id for fact in added.added]


async def propose(database: Database, account_id: UUID, *names: str) -> list[UUID]:
    proposals = [ProposedFact(value=Skill(name=name), evidence=name) for name in names]
    async with database.unit_of_work() as session:
        return [fact.id for fact in await add_proposed_facts(session, account_id, proposals)]


async def state(database: Database, account_id: UUID) -> SkillMatchStateRecord | None:
    async with database.unit_of_work() as session:
        return await session.get(SkillMatchStateRecord, account_id)


async def due_at(database: Database, account_id: UUID) -> datetime | None:
    stored = await state(database, account_id)
    return stored.next_matching_at if stored else None


async def due_ids(database: Database) -> set[UUID]:
    async with database.unit_of_work() as session:
        return set(await skill_matches.due_skill_matching_ids(session, 100))


async def claim(database: Database, account_id: UUID) -> SkillMatchingClaim | None:
    async with database.unit_of_work() as session:
        return await skill_matches.claim_skill_matching(session, account_id, LEASE_SECONDS)


async def claimed(database: Database, account_id: UUID) -> SkillMatchingClaim:
    taken = await claim(database, account_id)
    assert taken is not None
    return taken


async def run_due(database: Database, settings: Settings) -> None:
    async with database.unit_of_work() as session:
        await skill_matches.add_missing_skill_match_states(session)
    for account_id in await due_ids(database):
        await match_claimed_skills(
            await claimed(database, account_id), database=database, settings=settings
        )


async def end_lease(database: Database, account_id: UUID) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            update(SkillMatchStateRecord)
            .where(SkillMatchStateRecord.account_id == account_id)
            .values(leased_until=func.now())
        )


async def read(database: Database, account_id: UUID) -> AccountSkills:
    async with database.unit_of_work() as session:
        return await skill_matches.read_account_skills(session, account_id)


async def matched(database: Database, account_id: UUID) -> dict[UUID, set[int]]:
    async with database.unit_of_work() as session:
        rows = await session.scalars(
            select(SkillMatchRecord).where(SkillMatchRecord.account_id == account_id)
        )
        return {row.posting_id: set(row.positions) for row in rows}


async def row_versions(database: Database) -> set[tuple[str, str]]:
    async with database.unit_of_work() as session:
        result = await session.execute(
            select(
                literal_column("xmin::text", String), literal_column("ctid::text", String)
            ).select_from(SkillMatchRecord)
        )
        return {(row[0], row[1]) for row in result}


async def set_closed(database: Database, posting_id: UUID, closed: bool) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            update(JobPostingRecord)
            .where(JobPostingRecord.id == posting_id)
            .values(closed_at=func.now() if closed else None)
        )
        await skill_matches.mark_postings_changed(session, 0)


def serving(jobs: list[dict[str, JsonValue]]) -> httpx2.AsyncClient:
    transport = httpx2.MockTransport(lambda request: httpx2.Response(200, json={"jobs": jobs}))
    return httpx2.AsyncClient(transport=transport)


async def refresh(
    database: Database, settings: Settings, board_id: UUID, jobs: list[dict[str, JsonValue]]
) -> RefreshSummary:
    async with serving(jobs) as http:
        return await refresh_job_board(board_id, database=database, http=http, settings=settings)


async def assert_as_calculated_afresh(
    database: Database, settings: Settings, account_id: UUID
) -> None:
    fresh = await find_skill_matches(
        account_id, database=database, max_searches=settings.skill_match_max_searches
    )
    stored = await read(database, account_id)
    assert (stored.skills, stored.left_out) == (fresh.skills, fresh.left_out)
    assert await matched(database, account_id) == {
        posting_id: set(positions) for posting_id, positions in fresh.postings.items()
    }


async def test_a_run_stores_which_open_postings_name_which_skill(
    database: Database,
    settings: Settings,
    account_id: UUID,
    board_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(skill_matching, "_SEARCHES_AT_ONCE", 2)
    both = await post(database, board_id, "Python and Golang services.")
    one = await post(database, board_id, "Python scripts.")
    await post(database, board_id, "Python, but filled.", closed=True)
    await post(database, board_id, "Gardening.")
    python, go, golang, listed = await add_skills(
        database, account_id, "Python", "Go", "Golang", "Python, Django"
    )

    await run_due(database, settings)

    stored = await read(database, account_id)
    assert [(set(skill.fact_ids), skill.open_count) for skill in stored.skills] == [
        ({python, listed}, 2),
        ({go, golang}, 1),
        ({listed}, 0),
    ]
    assert await matched(database, account_id) == {both: {0, 1}, one: {0}}
    assert (stored.left_out, stored.failed_at) == (0, None)
    assert stored.matched_at is not None
    assert await due_ids(database) == set()


async def test_a_skill_that_cannot_be_searched_is_kept_without_a_count(
    database: Database, settings: Settings, account_id: UUID, board_id: UUID
) -> None:
    await post(database, board_id, "Gardening.")
    (unreadable,) = await add_skills(database, account_id, "Cooking")

    await run_due(database, settings)

    (skill,) = (await read(database, account_id)).skills
    assert (skill.fact_ids, skill.open_count) == ((unreadable,), None)
    assert await matched(database, account_id) == {}


async def test_removing_the_last_skill_takes_the_skills_and_matches_away(
    database: Database, settings: Settings, account_id: UUID, board_id: UUID
) -> None:
    await post(database, board_id, "Python scripts.")
    (python,) = await add_skills(database, account_id, "Python")
    await run_due(database, settings)

    await remove_fact(account_id, python, database=database)
    assert await due_ids(database) == {account_id}
    await run_due(database, settings)

    assert (await read(database, account_id)).skills == ()
    assert await matched(database, account_id) == {}


async def test_only_confirmed_skills_count_and_each_way_of_confirming_makes_a_run_due(
    database: Database, settings: Settings, account_id: UUID, board_id: UUID
) -> None:
    posting = await post(database, board_id, "Python, Kubernetes and Terraform.")
    first, second = await propose(database, account_id, "Python", "Kubernetes")
    certification = Certification(name="Terraform")
    await add_facts(account_id, [certification], since=None, database=database)
    assert await state(database, account_id) is None
    await run_due(database, settings)
    assert await matched(database, account_id) == {}

    await confirm_fact(account_id, first, database=database)
    assert await due_ids(database) == {account_id}
    await run_due(database, settings)
    assert await matched(database, account_id) == {posting: {0}}

    await confirm_certain_facts(account_id, [second], database=database)
    assert await due_ids(database) == {account_id}
    await run_due(database, settings)
    assert await matched(database, account_id) == {posting: {0, 1}}

    await confirm_fact(account_id, first, correction=Skill(name="Haskell"), database=database)
    assert await due_ids(database) == {account_id}
    await run_due(database, settings)
    assert await matched(database, account_id) == {posting: {0}}

    await save_user_fact(account_id, Skill(name="Golang"), database=database)
    assert await due_ids(database) == {account_id}


async def test_a_board_refresh_that_changes_postings_gathers_a_run_for_every_account(
    database: Database, settings: Settings, account_id: UUID, board_id: UUID
) -> None:
    other_id = await add_account(database, "other@example.com")
    await add_skills(database, account_id, "Python")
    await add_skills(database, other_id, "Espalier pruning")
    await run_due(database, settings)
    jobs = [FIRST, SECOND]

    before = await database_time(database)
    await refresh(database, settings, board_id, jobs)

    gathered = await due_at(database, account_id)
    assert gathered is not None
    assert before + GATHER <= gathered <= await database_time(database) + GATHER
    assert await due_ids(database) == set()

    await refresh(database, settings, board_id, jobs)
    jobs.pop()
    await refresh(database, settings, board_id, jobs)

    assert await due_at(database, account_id) == gathered, "a stream of changes put the run off"
    assert await due_at(database, other_id) is not None

    await add_skills(database, account_id, "Haskell")
    assert await due_ids(database) == {account_id}
    at_once = await due_at(database, account_id)
    jobs.append(greenhouse_job(3, content="Python again."))
    await refresh(database, settings, board_id, jobs)
    assert await due_at(database, account_id) == at_once, "a later change delayed an earlier one"

    await run_due(database, settings)
    await assert_as_calculated_afresh(database, settings, account_id)
    assert len(await matched(database, account_id)) == 2


class BoardChange(NamedTuple):
    earlier: list[list[dict[str, JsonValue]]]
    later: list[dict[str, JsonValue]]
    summary: RefreshSummary


@pytest.mark.parametrize(
    "change",
    [
        BoardChange([[FIRST]], [FIRST, SECOND], RefreshSummary(new=1, rejected=0)),
        BoardChange(
            [[FIRST]],
            [greenhouse_job(1, content="Python services.")],
            RefreshSummary(changed=1, rejected=0),
        ),
        BoardChange([[FIRST, SECOND]], [FIRST], RefreshSummary(closed=1, rejected=0)),
        BoardChange(
            [[FIRST, SECOND], [FIRST]], [FIRST, SECOND], RefreshSummary(reopened=1, rejected=0)
        ),
    ],
    ids=["new", "changed", "closed", "reopened"],
)
async def test_each_kind_of_board_change_makes_the_account_due(
    database: Database, settings: Settings, board_id: UUID, change: BoardChange
) -> None:
    account_id = await add_account(database)
    for jobs in change.earlier:
        await refresh(database, settings, board_id, jobs)
    await add_skills(database, account_id, "Python")
    await run_due(database, settings)
    assert await due_at(database, account_id) is None

    assert await refresh(database, settings, board_id, change.later) == change.summary

    assert await due_at(database, account_id) is not None


async def test_a_board_added_from_a_link_makes_the_account_due(
    database: Database, settings: Settings, account_id: UUID
) -> None:
    await add_skills(database, account_id, "Python")
    await run_due(database, settings)
    assert await due_at(database, account_id) is None

    async with serving([FIRST]) as http:
        await add_job_board_from_link(LINK, database=database, http=http, settings=settings)

    assert await due_at(database, account_id) is not None


async def test_a_refresh_that_changes_nothing_makes_no_run_due(
    database: Database, settings: Settings, account_id: UUID, board_id: UUID
) -> None:
    transport = httpx2.MockTransport(
        lambda request: httpx2.Response(200, json={"jobs": [greenhouse_job(1)]})
    )
    async with httpx2.AsyncClient(transport=transport) as http:
        await refresh_job_board(board_id, database=database, http=http, settings=settings)
        await add_skills(database, account_id, "Python")
        await run_due(database, settings)

        await refresh_job_board(board_id, database=database, http=http, settings=settings)

    assert await due_at(database, account_id) is None


async def test_accounts_with_skills_from_before_get_their_first_run_by_themselves(
    database: Database, settings: Settings, account_id: UUID, board_id: UUID
) -> None:
    posting = await post(database, board_id, "Python scripts.")
    await add_skills(database, account_id, "Python")
    async with database.unit_of_work() as session:
        await session.execute(delete(SkillMatchStateRecord))

    await run_due(database, settings)

    assert await matched(database, account_id) == {posting: {0}}


async def test_a_run_that_changes_nothing_writes_no_match_rows(
    database: Database, settings: Settings, account_id: UUID, board_id: UUID
) -> None:
    await post(database, board_id, "Python scripts.")
    await post(database, board_id, "Python and espalier pruning.")
    await add_skills(database, account_id, "Python", "Espalier pruning")
    await run_due(database, settings)
    before = await row_versions(database)

    async with database.unit_of_work() as session:
        await skill_matches.mark_skills_changed(session, account_id)
    await run_due(database, settings)

    assert len(before) == 2
    assert await row_versions(database) == before


async def test_a_change_made_during_a_run_makes_the_account_due_again(
    database: Database,
    settings: Settings,
    account_id: UUID,
    board_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    posting = await post(database, board_id, "Python and espalier pruning.")
    await add_skills(database, account_id, "Python")
    searched = skill_matching.find_skill_matches

    async def add_while_searching(*args: UUID, database: Database, max_searches: int) -> object:
        found = await searched(*args, database=database, max_searches=max_searches)
        await add_skills(database, account_id, "Espalier pruning")
        assert await claim(database, account_id) is None, "a second run was let in"
        return found

    monkeypatch.setattr(skill_matching, "find_skill_matches", add_while_searching)
    await run_due(database, settings)
    monkeypatch.undo()

    assert await matched(database, account_id) == {posting: {0}}
    assert await due_ids(database) == {account_id}
    await run_due(database, settings)
    assert await matched(database, account_id) == {posting: {0, 1}}


async def test_a_save_that_is_kept_waiting_holds_up_no_confirmation_or_refresh(
    database: Database, settings: Settings, account_id: UUID, board_id: UUID
) -> None:
    await post(database, board_id, "Python and espalier pruning.")
    await add_skills(database, account_id, "Python")
    await run_due(database, settings)
    await add_skills(database, account_id, "Espalier pruning")
    taken = await claimed(database, account_id)

    async with asyncio.TaskGroup() as tasks, database.unit_of_work() as holder:
        await holder.execute(select(SkillMatchRecord).with_for_update())
        tasks.create_task(match_claimed_skills(taken, database=database, settings=settings))
        await eventually(partial(is_blocked_on_a_lock, database))
        async with asyncio.timeout(5):
            await add_skills(database, account_id, "Whip grafting")
            async with database.unit_of_work() as session:
                await skill_matches.mark_postings_changed(session, 0)

    assert await due_ids(database) == {account_id}


async def test_marking_every_account_takes_their_rows_in_one_order(database: Database) -> None:
    first = await add_account(database)
    second = await add_account(database, "other@example.com")
    async with database.unit_of_work() as session:
        await skill_matches.mark_postings_changed(session, 0)
        # The changed row is stored anew, so an unordered read would now return it last.
        await session.execute(
            update(AccountRecord).where(AccountRecord.id == first).values(email="new@example.com")
        )
    async with database.unit_of_work() as session:
        assert list(await session.scalars(select(AccountRecord.id))) == [second, first]

    async def mark() -> None:
        async with database.unit_of_work() as session:
            await skill_matches.mark_postings_changed(session, 0)

    def row_of(account_id: UUID) -> Select[SkillMatchStateRecord]:
        return select(SkillMatchStateRecord).where(SkillMatchStateRecord.account_id == account_id)

    async with asyncio.TaskGroup() as tasks, database.unit_of_work() as holder:
        await holder.execute(row_of(first).with_for_update())
        tasks.create_task(mark())
        await eventually(partial(is_blocked_on_a_lock, database))
        await holder.execute(row_of(second).with_for_update(nowait=True))


async def test_a_run_that_outlived_its_lease_writes_nothing(
    database: Database, settings: Settings, account_id: UUID, board_id: UUID
) -> None:
    posting = await post(database, board_id, "Python scripts.")
    await add_skills(database, account_id, "Python")
    late = await claimed(database, account_id)
    assert await claim(database, account_id) is None
    await end_lease(database, account_id)
    assert await due_ids(database) == {account_id}
    newer = await claimed(database, account_id)
    assert (late.attempt, newer.attempt) == (1, 2)

    await match_claimed_skills(late, database=database, settings=settings)

    assert await matched(database, account_id) == {}
    assert (await read(database, account_id)).skills == ()
    await match_claimed_skills(newer, database=database, settings=settings)
    assert await matched(database, account_id) == {posting: {0}}


async def test_runs_that_never_finish_are_recorded_and_a_later_change_tries_again(
    database: Database, settings: Settings, account_id: UUID
) -> None:
    await add_skills(database, account_id, "Python")
    for attempt in range(1, settings.skill_match_max_attempts + 1):
        taken = await claimed(database, account_id)
        assert taken.attempt == attempt
        assert not await give_up_if_interrupted(taken, database=database, settings=settings)
        await end_lease(database, account_id)

    last = await claimed(database, account_id)
    assert await give_up_if_interrupted(last, database=database, settings=settings)

    assert (await read(database, account_id)).failed_at is not None
    assert await due_ids(database) == set()
    await add_skills(database, account_id, "Espalier pruning")
    await run_due(database, settings)
    assert (await read(database, account_id)).failed_at is None


async def test_an_account_sees_and_changes_only_its_own_rows(
    database: Database, settings: Settings, account_id: UUID, board_id: UUID
) -> None:
    other_id = await add_account(database, "other@example.com")
    python = await post(database, board_id, "Python scripts.")
    pruning = await post(database, board_id, "Espalier pruning.")
    (mine,) = await add_skills(database, account_id, "Python")
    (theirs,) = await add_skills(database, other_id, "Espalier pruning")
    await run_due(database, settings)

    assert await matched(database, account_id) == {python: {0}}
    assert await matched(database, other_id) == {pruning: {0}}
    assert [skill.fact_ids for skill in (await read(database, other_id)).skills] == [(theirs,)]

    await remove_fact(account_id, mine, database=database)
    await run_due(database, settings)
    assert await matched(database, other_id) == {pruning: {0}}


async def test_an_account_deleted_during_a_run_leaves_no_rows(
    database: Database, settings: Settings, account_id: UUID, board_id: UUID
) -> None:
    await post(database, board_id, "Python scripts.")
    await add_skills(database, account_id, "Python")
    taken = await claimed(database, account_id)

    await delete_account(database, account_id)
    await match_claimed_skills(taken, database=database, settings=settings)

    assert await claim(database, account_id) is None
    async with database.unit_of_work() as session:
        for table in (SkillMatchStateRecord, SkillMatchSkillRecord, SkillMatchRecord):
            assert await session.scalar(select(func.count()).select_from(table)) == 0


@pytest.mark.parametrize("gone", ["deleted", "closed"])
async def test_a_posting_that_goes_between_search_and_write_does_no_harm(
    database: Database,
    settings: Settings,
    board_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
    gone: str,
) -> None:
    account_id = await add_account(database)
    going = await post(database, board_id, "Python scripts.")
    staying = await post(database, board_id, "More Python.")
    await add_skills(database, account_id, "Python")
    searched = skill_matching.find_skill_matches

    async def lose_one(*args: UUID, database: Database, max_searches: int) -> object:
        found = await searched(*args, database=database, max_searches=max_searches)
        if gone == "closed":
            await set_closed(database, going, True)
        else:
            async with database.unit_of_work() as session:
                await session.execute(delete(JobPostingRecord).where(JobPostingRecord.id == going))
        return found

    monkeypatch.setattr(skill_matching, "find_skill_matches", lose_one)
    await run_due(database, settings)
    monkeypatch.undo()
    await run_due(database, settings)

    assert await matched(database, account_id) == {staying: {0}}


async def test_over_the_cap_the_skills_confirmed_first_are_kept(
    database: Database, settings: Settings, account_id: UUID, board_id: UUID
) -> None:
    capped = settings.model_copy(update={"skill_match_max_searches": 2})
    await post(database, board_id, "Python, espalier pruning and whip grafting.")
    later, first = await propose(database, account_id, "Whip grafting", "Python")
    await confirm_fact(account_id, first, database=database)
    (unreadable,) = await add_skills(database, account_id, "Cooking")
    await add_skills(database, account_id, "Espalier pruning")
    await confirm_fact(account_id, later, database=database)

    await run_due(database, capped)

    stored = await read(database, account_id)
    assert [skill.fact_ids for skill in stored.skills] == [(first,), (unreadable,)]
    assert stored.left_out == 2


async def test_after_any_order_of_changes_the_stored_result_is_the_fresh_one(
    database: Database, settings: Settings, account_id: UUID, board_id: UUID
) -> None:
    order = random.Random(1307)  # noqa: S311
    names = [
        "Python",
        "Espalier pruning",
        "Whip grafting",
        "Golang",
        "Go",
        "Cooking",
        "Python, Django",
    ]
    postings: dict[UUID, bool] = {}

    async def add_skill() -> None:
        await add_facts(
            account_id, [Skill(name=order.choice(names))], since=None, database=database
        )

    async def remove_skill() -> None:
        async with database.unit_of_work() as session:
            ids = list(await session.scalars(select(ProfileFactRecord.id)))
        if ids:
            await remove_fact(account_id, order.choice(sorted(ids)), database=database)

    async def add_posting() -> None:
        text = " and ".join(order.sample([*names[:5], "Django", "weeding"], 3))
        postings[await post(database, board_id, text)] = False
        async with database.unit_of_work() as session:
            await skill_matches.mark_postings_changed(session, 0)

    async def close_or_reopen() -> None:
        if postings:
            posting_id = order.choice(list(postings))
            postings[posting_id] = not postings[posting_id]
            await set_closed(database, posting_id, postings[posting_id])

    async def run() -> None:
        await run_due(database, settings)

    async def crash() -> None:
        for waiting in await due_ids(database):
            await claimed(database, waiting)
            await end_lease(database, waiting)

    changes = [add_skill, remove_skill, add_posting, close_or_reopen, run, crash]
    for _ in range(12):
        for change in order.choices(changes, k=6):
            await change()
        await run_due(database, settings)
        await assert_as_calculated_afresh(database, settings, account_id)
