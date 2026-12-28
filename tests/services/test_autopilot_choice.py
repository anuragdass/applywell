import asyncio
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.models import JobDecisionRecord
from applywell.schemas.autopilot import AutopilotRules, JobOffer
from applywell.schemas.career import Education
from applywell.schemas.job_fit import (
    ComparedRequirement,
    JobFit,
    ReadRequirements,
    YearsAsked,
    YearsComparison,
)
from applywell.schemas.job_traits import PreferenceMismatch
from applywell.schemas.open_jobs import JobSummary, ShownJob
from applywell.schemas.requirement_fit import AnsweredRequirement, Standing
from applywell.schemas.requirements import Strength
from applywell.services.autopilot_choice import choose_jobs, suits_for_certain, within_limits
from applywell.services.profile import save_user_fact
from tests.db.test_autopilot import switch_off, switch_on
from tests.services.requirement_fit.asking import Asks, was_read
from tests.services.test_fitting_jobs import wants
from tests.services.test_open_jobs import TODAY, Job, add_board, add_job, choose, days_before

BACHELORS = Asks("education", ("Bachelor's degree",))
MASTERS = Asks("education", ("Master's degree",))
FORKLIFT = Asks("certificate", ("Forklift licence",))


def compared(standing: Standing, strength: Strength = "must") -> ComparedRequirement:
    asked = Asks("skill", ("Pruning",), strength=strength).requirement()
    return ComparedRequirement(answered=AnsweredRequirement(requirement=asked, standing=standing))


def asks(*found: ComparedRequirement, partly_read: bool = False) -> ReadRequirements:
    return ReadRequirements(compared=found, partly_read=partly_read)


def years(comparison: YearsComparison) -> YearsAsked:
    return YearsAsked(
        minimum_years=3,
        evidence="3 years.",
        comparison=comparison,
        months_worked=30,
        worked_exactly=True,
    )


def shown(fit: JobFit, *, place_unclear: bool = False, by_hand_only: bool = False) -> ShownJob:
    return ShownJob(
        job=JobSummary(
            id=uuid4(),
            title="Gardener",
            company="Example Orchard",
            places=("Austin, TX",),
            place_unclear=place_unclear,
            workplace=None,
            published_at=None,
            url="https://jobs.example.com/1",
            by_hand_only=by_hand_only,
        ),
        fit=fit,
    )


FITS = JobFit(role="Gardener", years=years("met"), requirements=asks(compared("met")))


def test_a_job_that_nothing_speaks_against_suits() -> None:
    assert suits_for_certain(shown(FITS), may_miss=0)
    assert suits_for_certain(shown(FITS.model_copy(update={"years": None})), may_miss=0)
    assert not suits_for_certain(shown(FITS, place_unclear=True), may_miss=2)
    assert not suits_for_certain(shown(FITS, by_hand_only=True), may_miss=2)


@pytest.mark.parametrize(
    "doubt",
    [
        {"requirements": None},
        {"requirements": asks(compared("met"), partly_read=True)},
        {"requirements": asks()},
        {"requirements": asks(compared("not_found"))},
        {"requirements": asks(compared("met"), compared("short"))},
        {"years": years("short")},
        {"years": years("unknown")},
        {"years_unclear": True},
        {"mismatch": PreferenceMismatch(in_another_city=True)},
    ],
    ids=str,
)
def test_any_doubt_leaves_a_job_out_however_much_may_be_missing(doubt: dict[str, object]) -> None:
    assert not suits_for_certain(shown(FITS.model_copy(update=doubt)), may_miss=2)


@pytest.mark.parametrize(
    ("beside", "fewest"),
    [
        ((), 0),
        (("not_found",), 1),
        (("unclear",), 1),
        (("not_found", "unclear"), 2),
        (("not_found", "not_found", "unclear"), None),
    ],
)
def test_the_person_says_how_much_the_profile_may_leave_open(
    beside: tuple[Standing, ...], fewest: int | None
) -> None:
    found = shown(
        FITS.model_copy(update={"requirements": asks(compared("met"), *map(compared, beside))})
    )

    allowed = [most for most in range(3) if suits_for_certain(found, may_miss=most)]

    assert allowed == ([] if fewest is None else list(range(fewest, 3)))


@pytest.mark.parametrize("standing", ["short", "not_found", "unclear"])
def test_what_is_only_nice_to_have_does_not_count_against_the_person(standing: Standing) -> None:
    requirements = asks(compared("met"), compared(standing, "nice"))

    assert suits_for_certain(
        shown(FITS.model_copy(update={"requirements": requirements})), may_miss=0
    )


def test_the_best_are_taken_as_far_as_the_day_and_each_company_allow() -> None:
    first, second, third, gone, fourth, fifth = (uuid4() for _ in range(6))
    orchard, farm = JobOffer(company="orchard", room=2), JobOffer(company="farm", room=5)
    offers = {first: orchard, second: orchard, third: orchard, fourth: farm, fifth: farm}
    ranked = [first, second, third, gone, fourth, fifth]

    assert within_limits(ranked, offers, 3) == (first, second, fourth)
    assert within_limits(ranked, offers, 10) == (first, second, fourth, fifth)
    assert within_limits(ranked, offers, 0) == ()


@pytest.fixture
async def board_id(database: Database) -> UUID:
    return await add_board(database, "example-orchard", "Example Orchard")


@pytest.fixture
async def seeker(database: Database, account_id: UUID) -> UUID:
    """Wants to be a gardener, has a bachelor's degree, and has autopilot on."""
    await choose(database, account_id, "us")
    await wants(database, account_id, "Gardener")
    degree = Education(institution="Hillside College", degree="BSc")
    await save_user_fact(account_id, degree, database=database)
    await switch_on(database, account_id, AutopilotRules(per_day=3, may_miss=0))
    return account_id


async def read_job(
    database: Database, board_id: UUID, title: str, *asked: Asks, age: int = 1
) -> UUID:
    job = Job(description=f"{title}.", published=days_before(age), experience="none_stated")
    posting_id = await add_job(database, board_id, title, job)
    await was_read(database, posting_id, *asked)
    return posting_id


async def run(database: Database, settings: Settings, account_id: UUID) -> int:
    return await choose_jobs(account_id, today=TODAY, database=database, settings=settings)


async def chosen(database: Database) -> set[UUID]:
    async with database.unit_of_work() as session:
        found = await session.scalars(
            select(JobDecisionRecord.posting_id).where(
                JobDecisionRecord.by_agent, JobDecisionRecord.decision == "apply"
            )
        )
        return set(found)


async def test_only_the_jobs_that_suit_are_chosen(
    database: Database, settings: Settings, seeker: UUID, board_id: UUID
) -> None:
    fits = await read_job(database, board_id, "Gardener", BACHELORS)
    await read_job(database, board_id, "Head gardener", BACHELORS, MASTERS)
    await read_job(database, board_id, "Gardener on wheels", BACHELORS, FORKLIFT)
    await read_job(database, board_id, "Baker", BACHELORS)
    await add_job(database, board_id, "Unread gardener")

    assert await run(database, settings, seeker) == 1
    assert await chosen(database) == {fits}
    assert await run(database, settings, seeker) == 0


async def test_a_looser_rule_lets_in_what_the_profile_does_not_mention(
    database: Database, settings: Settings, seeker: UUID, board_id: UUID
) -> None:
    loose = await read_job(database, board_id, "Gardener on wheels", BACHELORS, FORKLIFT)
    await switch_on(database, seeker, AutopilotRules(per_day=3, may_miss=1))

    assert await run(database, settings, seeker) == 1
    assert await chosen(database) == {loose}


async def test_the_best_come_first_and_no_company_gets_too_many(
    database: Database, settings: Settings, seeker: UUID, board_id: UUID
) -> None:
    farm = await add_board(database, "far-farm", "Far Farm")
    newest = await read_job(database, board_id, "Gardener A", BACHELORS, age=1)
    newer = await read_job(database, board_id, "Gardener B", BACHELORS, age=2)
    await read_job(database, board_id, "Gardener C", BACHELORS, age=3)
    elsewhere = await read_job(database, farm, "Gardener D", BACHELORS, age=4)
    await read_job(database, farm, "Gardener E", BACHELORS, age=5)

    assert await run(database, settings, seeker) == 3
    assert await chosen(database) == {newest, newer, elsewhere}


async def test_two_runs_at_once_choose_no_more_than_one(
    database: Database, settings: Settings, seeker: UUID, board_id: UUID
) -> None:
    await switch_on(database, seeker, AutopilotRules(per_day=1, may_miss=0))
    farm = await add_board(database, "far-farm", "Far Farm")
    await read_job(database, board_id, "Gardener A", BACHELORS)
    await read_job(database, farm, "Gardener B", BACHELORS)

    counts = await asyncio.gather(*(run(database, settings, seeker) for _ in range(3)))

    assert sum(counts) == 1
    assert len(await chosen(database)) == 1


async def test_somebody_who_has_not_said_where_to_look_gets_nothing(
    database: Database, settings: Settings, account_id: UUID, board_id: UUID
) -> None:
    await switch_on(database, account_id)
    await read_job(database, board_id, "Gardener", BACHELORS)

    assert await run(database, settings, account_id) == 0


async def test_nothing_is_chosen_while_it_is_off(
    database: Database, settings: Settings, seeker: UUID, board_id: UUID
) -> None:
    await read_job(database, board_id, "Gardener", BACHELORS)
    await switch_off(database, seeker)

    assert await run(database, settings, seeker) == 0
    assert await chosen(database) == set()
