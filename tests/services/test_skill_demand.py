from uuid import UUID

import pytest

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.schemas.career import Education, Skill
from applywell.schemas.profile import FactValue
from applywell.schemas.skill_demand import PlannedSkill, SkillDemand, SkillPlan
from applywell.services import skill_plans
from applywell.services.profile import save_user_fact
from applywell.services.skill_demand import read_skill_demand
from applywell.services.skill_plans import TooManyPlansError, forget_plan, plan_skill
from tests.conftest import add_account
from tests.services.requirement_fit.asking import Asks
from tests.services.test_autopilot_choice import BACHELORS, FORKLIFT, board_id, read_job
from tests.services.test_fitting_jobs import wants
from tests.services.test_open_jobs import TODAY, add_job, choose

__all__ = ["board_id"]

DOCKER = Asks("skill", ("Docker",))
KUBERNETES = Asks("skill", ("Kubernetes",))


@pytest.fixture
async def seeker(database: Database, account_id: UUID) -> UUID:
    """Wants to be a gardener and has a bachelor's degree."""
    await choose(database, account_id, "us")
    await wants(database, account_id, "Gardener")
    await knows(database, account_id, Education(institution="Hillside College", degree="BSc"))
    return account_id


async def knows(database: Database, account_id: UUID, value: FactValue) -> None:
    await save_user_fact(account_id, value, database=database)


async def plan(
    database: Database, account_id: UUID, name: str, decided: SkillPlan = "learn"
) -> None:
    skill = PlannedSkill(name=name, kind="skill", plan=decided)
    await plan_skill(account_id, skill, database=database)


async def ask_in_jobs(database: Database, board_id: UUID, *jobs: tuple[Asks, ...]) -> list[UUID]:
    return [
        await read_job(database, board_id, f"Gardener {number}", *asked, age=number + 1)
        for number, asked in enumerate(jobs)
    ]


async def demand(database: Database, settings: Settings, account_id: UUID) -> SkillDemand:
    return await read_skill_demand(account_id, today=TODAY, database=database, settings=settings)


def counted(found: SkillDemand) -> dict[str, int]:
    return {skill.name: len(skill.jobs) for skill in found.wanted}


async def test_what_several_jobs_ask_for_and_the_profile_does_not_show_is_wanted(
    database: Database, settings: Settings, seeker: UUID, board_id: UUID
) -> None:
    await knows(database, seeker, Skill(name="Docker"))
    first, second, _ = await ask_in_jobs(
        database,
        board_id,
        (BACHELORS, DOCKER, Asks("skill", ("Kubernetes",), says="You run Kubernetes.")),
        (BACHELORS, DOCKER, Asks("skill", ("Kubernetes",), strength="nice", others=True)),
        (BACHELORS, DOCKER, FORKLIFT),
    )
    await add_job(database, board_id, "Unread gardener")

    found = await demand(database, settings, seeker)

    assert found.jobs_read == 3
    assert counted(found) == {"Kubernetes": 2}
    [required, wished] = found.wanted[0].jobs
    assert (required.job_id, wished.job_id) == (first, second)
    assert required.evidence == "You run Kubernetes."
    assert (required.is_required, wished.is_required) == (True, False)
    assert (required.has_alternatives, wished.has_alternatives) == (False, True)


async def test_a_choice_counts_for_each_name_unless_the_profile_shows_one(
    database: Database, settings: Settings, seeker: UUID, board_id: UUID
) -> None:
    either = Asks("skill", ("Docker", "Kubernetes"))
    await ask_in_jobs(database, board_id, (either,), (either,))

    found = await demand(database, settings, seeker)

    assert counted(found) == {"Docker": 2, "Kubernetes": 2}
    assert all(job.has_alternatives for skill in found.wanted for job in skill.jobs)

    await knows(database, seeker, Skill(name="Docker"))
    assert counted(await demand(database, settings, seeker)) == {}


async def test_spellings_of_one_skill_are_counted_together_under_the_most_common(
    database: Database, settings: Settings, seeker: UUID, board_id: UUID
) -> None:
    await ask_in_jobs(
        database,
        board_id,
        (Asks("skill", ("Postgres",)),),
        (Asks("skill", ("PostgreSQL",)),),
        (Asks("skill", ("PostgreSQL",)), Asks("skill", ("postgresql",), strength="nice")),
    )

    assert counted(await demand(database, settings, seeker)) == {"PostgreSQL": 3}


async def test_a_name_of_several_skills_counts_for_those_that_are_asked_for_alone(
    database: Database, settings: Settings, seeker: UUID, board_id: UUID
) -> None:
    both = Asks("skill", ("Docker/Kubernetes",))
    await ask_in_jobs(database, board_id, (both,), (both,))
    assert counted(await demand(database, settings, seeker)) == {"Docker/Kubernetes": 2}

    await read_job(database, board_id, "Gardener 7", KUBERNETES)
    assert counted(await demand(database, settings, seeker)) == {"Kubernetes": 3}


async def test_time_in_something_counts_only_where_another_job_asks_for_it_as_a_skill(
    database: Database, settings: Settings, seeker: UUID, board_id: UUID
) -> None:
    years = Asks("experience", ("Kubernetes",), years=3)
    farming = Asks("experience", ("vertical farming",), years=3)
    await ask_in_jobs(database, board_id, (years, farming), (years, farming))
    assert counted(await demand(database, settings, seeker)) == {}

    await read_job(database, board_id, "Gardener 7", KUBERNETES)
    assert counted(await demand(database, settings, seeker)) == {"Kubernetes": 3}


async def test_what_alone_stands_in_the_way_comes_first(
    database: Database, settings: Settings, seeker: UUID, board_id: UUID
) -> None:
    welding = Asks("skill", ("Welding",))
    await ask_in_jobs(
        database,
        board_id,
        (BACHELORS, welding),
        (BACHELORS, welding, DOCKER, KUBERNETES),
        (BACHELORS, DOCKER, KUBERNETES),
        (DOCKER, Asks("skill", ("Kubernetes",), strength="nice"), FORKLIFT),
    )

    found = await demand(database, settings, seeker)

    assert [(skill.name, skill.only_thing_missing) for skill in found.wanted] == [
        ("Welding", 1),
        ("Docker", 0),
        ("Kubernetes", 0),
    ]


async def test_what_the_profile_holds_beside_it_is_named(
    database: Database, settings: Settings, seeker: UUID, board_id: UUID
) -> None:
    await knows(database, seeker, Skill(name="React"))
    native = Asks("skill", ("React Native",))
    await ask_in_jobs(database, board_id, (native,), (native,))

    [skill] = (await demand(database, settings, seeker)).wanted

    assert (skill.name, skill.near) == ("React Native", ("React",))


async def test_a_planned_skill_leaves_the_list_and_is_kept_apart(
    database: Database, settings: Settings, seeker: UUID, board_id: UUID
) -> None:
    asked = (Asks("skill", ("PostgreSQL",)), DOCKER, KUBERNETES)
    await ask_in_jobs(database, board_id, asked, asked)
    await plan(database, seeker, "Postgres")
    await plan(database, seeker, "Docker", "not_for_me")

    found = await demand(database, settings, seeker)

    assert counted(found) == {"Kubernetes": 2}
    assert [(it.skill.name, it.skill.plan, it.asked_by) for it in found.planned] == [
        ("Docker", "not_for_me", 2),
        ("Postgres", "learn", 2),
    ]

    await plan(database, seeker, "Docker", "learn")
    await forget_plan(seeker, "Postgres", database=database)
    found = await demand(database, settings, seeker)
    assert set(counted(found)) == {"Kubernetes", "PostgreSQL"}
    assert [(it.skill.name, it.skill.plan) for it in found.planned] == [("Docker", "learn")]


async def test_a_plan_ends_once_the_profile_shows_the_skill(
    database: Database, settings: Settings, seeker: UUID, board_id: UUID
) -> None:
    await ask_in_jobs(database, board_id, (KUBERNETES,), (KUBERNETES,))
    await plan(database, seeker, "Kubernetes")
    await knows(database, seeker, Skill(name="Kubernetes"))

    found = await demand(database, settings, seeker)

    assert (found.wanted, found.planned) == ((), ())


async def test_plans_belong_to_one_account(
    database: Database, settings: Settings, seeker: UUID, board_id: UUID
) -> None:
    await ask_in_jobs(database, board_id, (KUBERNETES,), (KUBERNETES,))
    other = await add_account(database, "other@example.com")
    await plan(database, other, "Kubernetes")
    await forget_plan(other, "Docker", database=database)

    assert counted(await demand(database, settings, seeker)) == {"Kubernetes": 2}


async def test_no_more_can_be_planned_than_are_compared_at_once(
    database: Database, account_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(skill_plans, "PLANS_MAX", 2)
    await plan(database, account_id, "Docker")
    await plan(database, account_id, "Kubernetes")
    await plan(database, account_id, "Docker", "not_for_me")

    with pytest.raises(TooManyPlansError):
        await plan(database, account_id, "Welding")


async def test_without_a_job_that_was_read_nothing_is_said(
    database: Database, settings: Settings, seeker: UUID, board_id: UUID
) -> None:
    await add_job(database, board_id, "Gardener")

    assert await demand(database, settings, seeker) == SkillDemand(jobs_read=0, wanted=())
