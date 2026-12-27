"""What a later reading offers after the person corrected what an earlier one read."""

import asyncio
from uuid import UUID

import pytest
from sqlalchemy import select, update

from applywell.db import profile_facts
from applywell.db.connection import Database
from applywell.db.models import ProfileFactRecord
from applywell.db.profile_facts import FactNotFoundError, UnreadableFactError
from applywell.schemas.career import (
    CareerValue,
    Certification,
    Education,
    Job,
    Language,
    Link,
    Skill,
)
from applywell.schemas.profile import Fact
from applywell.schemas.resume_facts import CheckedResume, Doubt
from applywell.services.career_facts import confirm_certain_facts, read_career_facts
from applywell.services.fact_repeats import values_to_remember
from applywell.services.profile import confirm_fact, remove_fact, save_user_fact
from tests.conftest import eventually, is_blocked_on_a_lock
from tests.db.test_resume_facts import facts, read
from tests.services.checked_resumes import (
    checked,
    employment,
    link,
    named,
    position,
    skill,
    study,
)


def resume(
    *points: str,
    titles: tuple[str, ...] = ("Gardener",),
    skills: tuple[str, ...] = ("Pruning",),
    courses: tuple[str, ...] = ("BSc",),
) -> CheckedResume:
    positions = tuple(
        position(title, location="Pune", highlights=points or ("Grew pears",)) for title in titles
    )
    return checked(
        experience=(employment("Orchard Works", *positions),),
        education=tuple(study(degree=degree, field="Botany") for degree in courses),
        skills=tuple(skill(name) for name in skills),
        certifications=(named("First Aid"),),
        languages=(named("Marathi"),),
        links=(link("https://example.com/asha"),),
    )


READ = resume()
JOB = Job(employer="Orchard Works", title="Gardener", location="Pune", highlights=("Grew pears",))
CORRECTIONS: dict[str, tuple[CareerValue, CareerValue]] = {
    "job": (
        JOB.model_copy(update={"location": "Mumbai"}),
        JOB.model_copy(update={"location": "Mumbai", "title": "Head Gardener"}),
    ),
    "education": (
        Education(institution="Hillside College", degree="BSc", field="Zoology"),
        Education(institution="Valley College", degree="MSc", field="Zoology"),
    ),
    "skill": (Skill(name="Grafting"), Skill(name="Budding")),
    "certification": (Certification(name="Lifesaving"), Certification(name="Rescue Diving")),
    "language": (Language(name="Konkani"), Language(name="Tulu")),
    "link": (
        Link(link_kind="other", url="https://example.com/asha-rao"),
        Link(link_kind="portfolio", url="https://example.com/asha-r"),
    ),
}


async def of_kind(database: Database, account_id: UUID, kind: str) -> list[Fact]:
    return [fact for fact in await facts(database, account_id) if fact.value.kind == kind]


async def waiting(database: Database, account_id: UUID) -> list[Fact]:
    return [fact for fact in await facts(database, account_id) if fact.confirmed_at is None]


async def confirm_all_clear(database: Database, account_id: UUID) -> None:
    view = await read_career_facts(account_id, database=database)
    await confirm_certain_facts(account_id, view.certain_ids, database=database)


async def remembered(database: Database, fact_id: UUID) -> list[dict[str, object]] | None:
    async with database.unit_of_work() as session:
        return await session.scalar(
            select(ProfileFactRecord.former_values).where(ProfileFactRecord.id == fact_id)
        )


def stored(*values: CareerValue) -> list[dict[str, object]]:
    return [value.model_dump(mode="json", exclude={"kind"}) for value in values]


def shown(found: list[Fact]) -> list[tuple[UUID, object, bool]]:
    return [(fact.id, fact.value, fact.confirmed_at is not None) for fact in found]


@pytest.mark.parametrize("confirmed_first", [False, True])
@pytest.mark.parametrize("kind", CORRECTIONS)
async def test_reading_again_never_offers_the_wording_that_was_corrected(
    database: Database, account_id: UUID, kind: str, confirmed_first: bool
) -> None:
    first, second = CORRECTIONS[kind]
    await read(database, account_id, READ)
    [offered] = await of_kind(database, account_id, kind)
    if confirmed_first:
        await confirm_fact(account_id, offered.id, database=database)
        [offered] = await of_kind(database, account_id, kind)

    once = await confirm_fact(account_id, offered.id, correction=first, database=database)
    await read(database, account_id, READ, version=2)

    assert shown(await of_kind(database, account_id, kind)) == [(once.id, first, True)]

    twice = await confirm_fact(account_id, once.id, correction=second, database=database)
    await read(database, account_id, READ, version=3)
    await confirm_all_clear(database, account_id)

    assert shown(await of_kind(database, account_id, kind)) == [(twice.id, second, True)]
    assert isinstance(offered.value, type(first))
    assert await remembered(database, twice.id) == stored(offered.value, first)


async def test_a_job_whose_points_are_split_differently_is_not_offered_as_clear(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id, resume("Grew pears and plums"))
    await confirm_all_clear(database, account_id)

    await read(database, account_id, resume("Grew pears", "Grew plums"), version=2)

    [job] = await waiting(database, account_id)
    view = await read_career_facts(account_id, database=database)
    assert (job.value.kind, job.doubts) == ("job", (Doubt.LIKE_A_CONFIRMED_JOB,))
    assert view.certain_ids == ()

    await confirm_fact(account_id, job.id, database=database)
    await read(database, account_id, resume("Grew pears", "Grew plums"), version=3)

    assert len(await of_kind(database, account_id, "job")) == 2
    assert await waiting(database, account_id) == []


async def test_what_is_new_in_a_changed_resume_is_offered_as_clear(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id, READ)
    await confirm_all_clear(database, account_id)
    changed = resume(
        titles=("Gardener", "Head Gardener"), skills=("Pruning", "Budding"), courses=("BSc",)
    )

    await read(database, account_id, changed, version=2)

    assert [(fact.value, fact.doubts) for fact in await waiting(database, account_id)] == [
        (JOB.model_copy(update={"title": "Head Gardener"}), ()),
        (Skill(name="Budding"), ()),
    ]


async def test_removing_a_corrected_fact_removes_what_it_was_before(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id, READ)
    [offered] = await of_kind(database, account_id, "job")
    corrected = await confirm_fact(
        account_id, offered.id, correction=CORRECTIONS["job"][0], database=database
    )
    await remove_fact(account_id, corrected.id, database=database)

    await read(database, account_id, READ, version=2)

    assert [(fact.value, fact.doubts) for fact in await of_kind(database, account_id, "job")] == [
        (JOB, ())
    ]


async def test_every_value_a_corrected_fact_had_is_remembered_once(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id, READ)
    [offered] = await of_kind(database, account_id, "skill")
    as_read = await confirm_fact(
        account_id, offered.id, correction=Skill(name="Pruning"), database=database
    )
    assert await remembered(database, as_read.id) == []

    fact_id = as_read.id
    for name in ("Secateurs", "PRUNING", "Loppers"):
        changed = await confirm_fact(
            account_id, fact_id, correction=Skill(name=name), database=database
        )
        fact_id = changed.id

    assert await remembered(database, fact_id) == stored(
        Skill(name="PRUNING"), Skill(name="Secateurs")
    )


async def test_a_value_a_later_reading_agreed_with_does_not_come_back(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id, resume(skills=("Postgress",)))
    [offered] = await of_kind(database, account_id, "skill")
    once = await confirm_fact(
        account_id, offered.id, correction=Skill(name="Postgres"), database=database
    )
    updated = resume(skills=("Postgres",))
    await read(database, account_id, updated, version=2)
    await confirm_fact(account_id, once.id, correction=Skill(name="PostgreSQL"), database=database)

    await read(database, account_id, updated, version=3)

    assert [fact.value for fact in await of_kind(database, account_id, "skill")] == [
        Skill(name="PostgreSQL")
    ]


async def test_what_the_person_typed_and_then_changed_is_remembered(
    database: Database, account_id: UUID
) -> None:
    typed = await save_user_fact(account_id, Skill(name="Grafting"), database=database)
    await confirm_fact(account_id, typed.id, correction=Skill(name="Budding"), database=database)

    await read(database, account_id, resume(skills=("Grafting",)))

    assert [fact.value for fact in await of_kind(database, account_id, "skill")] == [
        Skill(name="Budding")
    ]


async def test_a_course_read_with_its_subject_inside_the_degree_is_not_offered_as_clear(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id, READ)
    await confirm_all_clear(database, account_id)
    cut_elsewhere = checked(education=(study(degree="BSc Botany"),))

    await read(database, account_id, cut_elsewhere, version=2)

    [course] = await waiting(database, account_id)
    view = await read_career_facts(account_id, database=database)
    assert course.doubts == (Doubt.LIKE_A_CONFIRMED_COURSE,)
    assert view.certain_ids == ()


async def test_a_skill_corrected_to_a_part_of_itself_does_not_come_back_whole(
    database: Database, account_id: UUID
) -> None:
    two_in_one = resume(skills=("Pruning/Grafting",))
    await read(database, account_id, two_in_one)
    [offered] = await of_kind(database, account_id, "skill")
    await confirm_fact(account_id, offered.id, correction=Skill(name="Pruning"), database=database)

    await read(database, account_id, two_in_one, version=2)

    assert [fact.value for fact in await of_kind(database, account_id, "skill")] == [
        Skill(name="Pruning")
    ]


async def test_of_two_corrections_at_once_the_second_finds_nothing(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id, READ)
    [offered] = await of_kind(database, account_id, "skill")

    async with database.unit_of_work() as session:
        first = await profile_facts.confirm_fact(
            session,
            account_id,
            offered.id,
            Skill(name="Secateurs"),
            kept_of=values_to_remember,
        )
        second = asyncio.ensure_future(
            confirm_fact(account_id, offered.id, correction=Skill(name="Saws"), database=database)
        )
        await eventually(lambda: is_blocked_on_a_lock(database))

    with pytest.raises(FactNotFoundError):
        await second
    assert await remembered(database, first.id) == stored(Skill(name="Pruning"))


async def test_what_a_fact_was_before_shows_in_no_repr_and_no_error(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id, READ)
    [offered] = await of_kind(database, account_id, "job")
    corrected = await confirm_fact(
        account_id, offered.id, correction=CORRECTIONS["job"][0], database=database
    )

    async with database.unit_of_work() as session:
        settled = await profile_facts.list_settled_facts(session, account_id)
    assert "Pune" not in repr(settled)
    assert "Mumbai" not in repr(settled)

    async with database.unit_of_work() as session:
        await session.execute(
            update(ProfileFactRecord)
            .where(ProfileFactRecord.id == corrected.id)
            .values(former_values=[{"shoe": "Secret"}])
        )
    with pytest.raises(UnreadableFactError) as failed:
        async with database.unit_of_work() as session:
            await profile_facts.list_settled_facts(session, account_id)
    assert str(failed.value) == (
        f"the stored fact {corrected.id} of kind 'job' does not fit its model"
    )
    assert failed.value.__suppress_context__
