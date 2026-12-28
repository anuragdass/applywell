from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import delete, select, update

from applywell.config import Settings
from applywell.db import posting_verdicts
from applywell.db.connection import Database
from applywell.db.models import AccountRecord, JobPostingRecord, PostingVerdictRecord
from applywell.schemas.career import Achievement, Education, Skill
from applywell.schemas.career import Job as WorkedJob
from applywell.schemas.open_jobs import JobView
from applywell.schemas.resume_facts import PartialDate
from applywell.services.job_decisions import decide_on_job
from applywell.services.job_requirements import NEAR_NAME_MAX_LENGTH
from applywell.services.open_jobs import read_best_jobs, read_job
from applywell.services.posting_comparison import compare_read_postings
from applywell.services.profile import confirm_fact, remove_fact, save_user_fact
from tests.conftest import add_account
from tests.services.requirement_fit.asking import Asks, was_read
from tests.services.test_fitting_jobs import listed, wants
from tests.services.test_open_jobs import (
    TODAY,
    Job,
    add_board,
    add_job,
    choose,
    days_before,
    titles,
)

MASTERS = Asks("education", ("Master's degree",), says="A master's degree is required.")
BACHELORS = Asks("education", ("Bachelor's degree",))
BACHELOR = Education(institution="Hillside College", degree="BSc")


@pytest.fixture
async def board_id(database: Database) -> UUID:
    return await add_board(database, "example-orchard", "Example Orchard")


@pytest.fixture
async def person(database: Database, account_id: UUID) -> UUID:
    """Wants to be a gardener and has a bachelor's degree."""
    await choose(database, account_id, "us")
    await wants(database, account_id, "Gardener")
    await save_user_fact(account_id, BACHELOR, database=database)
    return account_id


def saying(description: str, *, age: int = 1, same_job: UUID | None = None) -> Job:
    return Job(description=description, published=days_before(age), same_job=same_job)


async def compare(
    database: Database, settings: Settings, account_id: UUID, days_later: int = 0
) -> None:
    await compare_read_postings(
        account_id, today=TODAY + timedelta(days=days_later), database=database, settings=settings
    )


async def verdicts(database: Database, account_id: UUID) -> dict[str, bool]:
    async with database.unit_of_work() as session:
        found = await session.scalars(
            select(PostingVerdictRecord).where(PostingVerdictRecord.account_id == account_id)
        )
        return {one.text_key: one.ruled_out for one in found}


async def due_accounts(database: Database, limit: int = 10, days_later: int = 0) -> set[UUID]:
    async with database.unit_of_work() as session:
        found = await posting_verdicts.accounts_to_compare(
            session, TODAY + timedelta(days=days_later), limit
        )
    return set(found)


async def shown(database: Database, account_id: UUID, view: JobView) -> list[str]:
    return titles(await listed(database, account_id, view))


async def test_a_job_that_demands_more_moves_from_one_list_to_the_other(
    database: Database, settings: Settings, board_id: UUID, person: UUID
) -> None:
    beyond = await add_job(database, board_id, "Head gardener", saying("One."))
    await was_read(database, beyond, MASTERS)
    within = await add_job(database, board_id, "Junior gardener", saying("Two."))
    await was_read(database, within, BACHELORS)
    await add_job(database, board_id, "Unread gardener", saying("Three."))
    before = await listed(database, person)

    await compare(database, settings, person)

    after, left_out = await listed(database, person), await listed(database, person, "unfit")
    assert (before.total, before.left_out) == (3, 0)
    assert set(titles(after)) == {"Junior gardener", "Unread gardener"}
    assert (after.total, after.left_out) == (2, 1)
    assert (titles(left_out), left_out.total, left_out.left_out) == (["Head gardener"], 1, 1)
    assert left_out.view == "unfit"
    assert len(await shown(database, person, "all")) == 3
    best = await read_best_jobs(person, today=TODAY, limit=10, database=database)
    assert set(best) >= {within}
    assert beyond not in best


async def test_a_job_that_asks_too_many_years_is_on_the_list_of_those_left_out(
    database: Database, board_id: UUID, person: UUID
) -> None:
    worked = WorkedJob(title="Gardener", start=PartialDate(year=2025, month=1), current=True)
    await save_user_fact(person, worked, database=database)
    await add_job(database, board_id, "Head gardener", Job(asks_years=20))
    await add_job(database, board_id, "Baker", Job(asks_years=20))

    assert await shown(database, person, "unfit") == ["Head gardener"]
    assert await shown(database, person, "matching") == []


async def test_a_job_is_left_out_only_when_every_copy_of_it_is(
    database: Database, settings: Settings, board_id: UUID, person: UUID
) -> None:
    first = await add_job(database, board_id, "Gardener", saying("One."))
    second = await add_job(database, board_id, "Gardener", saying("Two.", same_job=first))
    async with database.unit_of_work() as session:
        await session.execute(
            update(JobPostingRecord).where(JobPostingRecord.id == first).values(same_job_id=first)
        )
    await was_read(database, first, MASTERS)
    await compare(database, settings, person)

    kept = await listed(database, person)
    assert [job.job.id for job in kept.jobs] == [second]
    assert (kept.total, kept.left_out) == (1, 0)
    assert await shown(database, person, "unfit") == []

    await was_read(database, second, MASTERS)
    await compare(database, settings, person)
    left_out = await listed(database, person, "unfit")
    assert (left_out.total, len(left_out.jobs)) == (1, 1)
    assert await shown(database, person, "matching") == []


async def test_the_list_of_those_left_out_is_paged_and_keeps_to_its_own_pages(
    database: Database,
    settings: Settings,
    board_id: UUID,
    person: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("applywell.services.open_jobs.OPEN_JOBS_PAGE_SIZE", 2)
    for age in range(3):
        posting_id = await add_job(
            database, board_id, f"Gardener {age}", saying(f"Text {age}", age=age)
        )
        await was_read(database, posting_id, MASTERS)
    await compare(database, settings, person)

    first = await listed(database, person, "unfit")
    second = await listed(database, person, "unfit", cursor=first.next_cursor)

    assert titles(first) + titles(second) == ["Gardener 0", "Gardener 1", "Gardener 2"]
    with pytest.raises(Exception, match="not a cursor"):
        await listed(database, person, "matching", cursor=first.next_cursor)


async def test_a_job_left_out_can_be_chosen_and_leaves_the_list(
    database: Database, settings: Settings, board_id: UUID, person: UUID
) -> None:
    posting_id = await add_job(database, board_id, "Gardener")
    await was_read(database, posting_id, MASTERS)
    await compare(database, settings, person)

    await decide_on_job(person, posting_id, "apply", database=database)

    assert await shown(database, person, "unfit") == []


async def test_a_changed_profile_brings_the_job_back(
    database: Database, settings: Settings, board_id: UUID, person: UUID
) -> None:
    posting_id = await add_job(database, board_id, "Gardener")
    text_key = await was_read(database, posting_id, MASTERS)
    await compare(database, settings, person)
    assert await verdicts(database, person) == {text_key: True}
    assert await due_accounts(database) == set()

    added = await save_user_fact(
        person, Education(institution="Hillside College", degree="MSc"), database=database
    )
    assert await due_accounts(database) == {person}
    await compare(database, settings, person)
    assert await verdicts(database, person) == {text_key: False}

    await confirm_fact(
        person,
        added.id,
        correction=Education(institution="Hillside College", degree="BA"),
        database=database,
    )
    await compare(database, settings, person)
    assert await verdicts(database, person) == {text_key: True}


async def test_a_removed_fact_makes_the_verdicts_due(
    database: Database, settings: Settings, board_id: UUID, person: UUID
) -> None:
    skill = await save_user_fact(person, Skill(name="Pruning"), database=database)
    await was_read(database, await add_job(database, board_id, "Gardener"), MASTERS)
    await compare(database, settings, person)

    await remove_fact(person, skill.id, database=database)

    assert await due_accounts(database) == {person}


async def test_the_next_day_counts_the_time_worked_anew(
    database: Database, settings: Settings, board_id: UUID, person: UUID
) -> None:
    worked = WorkedJob(title="Gardener", start=PartialDate(year=2024, month=1), current=True)
    await save_user_fact(person, worked, database=database)
    posting_id = await add_job(database, board_id, "Gardener")
    text_key = await was_read(database, posting_id, Asks("experience", (None,), 5))
    await compare(database, settings, person)
    assert await verdicts(database, person) == {text_key: True}

    a_year_and_more = 700
    assert await due_accounts(database, days_later=a_year_and_more) == {person}
    await compare(database, settings, person, days_later=a_year_and_more)

    assert await verdicts(database, person) == {text_key: False}


async def test_many_postings_are_compared_in_parts(
    database: Database, settings: Settings, board_id: UUID, person: UUID
) -> None:
    keys = [
        await was_read(
            database, await add_job(database, board_id, "Gardener", saying(f"{number}")), asks
        )
        for number, asks in enumerate((MASTERS, BACHELORS, MASTERS, BACHELORS, MASTERS))
    ]

    await compare(database, settings.model_copy(update={"posting_comparison_batch": 2}), person)

    assert await verdicts(database, person) == dict(
        zip(keys, (True, False, True, False, True), strict=True)
    )


async def test_accounts_are_kept_apart_and_some_at_a_time(
    database: Database, settings: Settings, board_id: UUID, person: UUID
) -> None:
    other = await add_account(database, "other@example.com")
    await save_user_fact(
        other, Education(institution="Hillside College", degree="PhD"), database=database
    )
    without_facts = await add_account(database, "new@example.com")
    text_key = await was_read(database, await add_job(database, board_id, "Gardener"), MASTERS)

    assert await due_accounts(database) == {person, other}
    assert len(await due_accounts(database, limit=1)) == 1
    for account_id in (person, other, without_facts):
        await compare(database, settings, account_id)

    assert await verdicts(database, person) == {text_key: True}
    assert await verdicts(database, other) == {text_key: False}
    assert await verdicts(database, without_facts) == {}


async def test_a_closed_posting_is_not_compared(
    database: Database, settings: Settings, board_id: UUID, person: UUID
) -> None:
    posting_id = await add_job(database, board_id, "Gardener", Job(closed=True))
    await was_read(database, posting_id, MASTERS)

    assert await due_accounts(database) == set()
    await compare(database, settings, person)
    assert await verdicts(database, person) == {}


async def test_a_run_with_older_facts_is_put_right_by_the_next(
    database: Database, settings: Settings, board_id: UUID, person: UUID
) -> None:
    text_key = await was_read(database, await add_job(database, board_id, "Gardener"), MASTERS)
    await compare(database, settings, person)
    async with database.unit_of_work() as session:
        await posting_verdicts.save_verdicts(session, person, "of older facts", {text_key: False})

    assert await due_accounts(database) == {person}
    await compare(database, settings, person)
    assert await verdicts(database, person) == {text_key: True}


async def test_nothing_is_written_for_a_deleted_account(
    database: Database, board_id: UUID, person: UUID
) -> None:
    text_key = await was_read(database, await add_job(database, board_id, "Gardener"), MASTERS)
    async with database.unit_of_work() as session:
        await session.execute(delete(AccountRecord).where(AccountRecord.id == person))
    async with database.unit_of_work() as session:
        await posting_verdicts.save_verdicts(session, person, "any", {text_key: True})

    assert await verdicts(database, person) == {}


async def test_a_card_says_how_each_requirement_stands_at_once(
    database: Database, board_id: UUID, person: UUID
) -> None:
    await save_user_fact(person, Skill(name="React Native"), database=database)
    posting_id = await add_job(database, board_id, "Gardener")
    unread = await read_job(person, posting_id, today=TODAY, database=database)
    await was_read(
        database,
        posting_id,
        MASTERS,
        Asks("skill", ("React",)),
        Asks("skill", ("Excavator",), strength="used"),
    )

    found = await read_job(person, posting_id, today=TODAY, database=database)
    [listed_job] = (await listed(database, person)).jobs

    assert unread.fit.requirements is None
    assert found.fit.requirements is not None
    assert [
        (one.answered.requirement.any_of[0].name, one.answered.standing, one.near)
        for one in found.fit.requirements.compared
    ] == [("Master's degree", "short", ("BSc",)), ("React", "unclear", ("React Native",))]
    assert listed_job.fit == found.fit


async def test_an_achievement_that_may_answer_a_requirement_is_named_in_short(
    person: UUID, board_id: UUID, database: Database
) -> None:
    prize = Achievement(name=f"Won the Kubernetes prize for {'very ' * 20}good work")
    await save_user_fact(person, prize, database=database)
    posting_id = await add_job(database, board_id, "Gardener")
    await was_read(database, posting_id, Asks("skill", ("Kubernetes",)))

    found = await read_job(person, posting_id, today=TODAY, database=database)

    assert found.fit.requirements is not None
    [compared] = found.fit.requirements.compared
    [near] = compared.near
    assert compared.answered.standing == "unclear"
    assert near.startswith("Won the Kubernetes prize for very")
    assert near.endswith("…")
    assert len(near) <= NEAR_NAME_MAX_LENGTH
