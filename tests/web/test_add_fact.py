import asyncio
import logging
import re
from typing import Annotated
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx2
import pytest
from pydantic import Field, TypeAdapter
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import array

from applywell.db.connection import Database
from applywell.db.models import ProfileFactRecord
from applywell.schemas.career import (
    CAREER_KINDS,
    Achievement,
    CareerKind,
    CareerValue,
    Certification,
    Education,
    Job,
    Language,
    Link,
    Skill,
)
from applywell.schemas.profile import Fact
from applywell.schemas.resume_facts import Doubt
from applywell.services.profile import (
    CAREER_FACTS_MAX,
    add_facts,
    read_facts_including_unconfirmed,
)
from applywell.web.career_form import NAMES_PER_FORM_MAX, NO_ADDRESS, NO_NAME, NO_NAME_GIVEN
from applywell.web.check_wording import (
    ALL_ON_THE_LIST,
    ALREADY_HAS,
    WAITS_ON_THE_LIST,
    full_sentence,
)
from tests.db.test_resume_facts import read
from tests.services.checked_resumes import checked, employment, named, position, skill
from tests.web.conftest import RunningApp
from tests.web.markup import element, elements
from tests.web.resume_uploads import account_of
from tests.web.test_check_page import PATH, a_read_resume
from tests.web.test_correct_fact import filled

ADDED_PATH = re.compile(r"/profile/check\?said=added&of=([0-9a-f-]+)&at=\1[^#]*#said")
TYPED: dict[CareerKind, tuple[dict[str, str], CareerValue]] = {
    "job": (
        {"title": "Head Gardener", "employer": "Orchard Works"},
        Job(title="Head Gardener", employer="Orchard Works"),
    ),
    "education": ({"degree": "BSc"}, Education(degree="BSc")),
    "skill": ({"name": "Pruning"}, Skill(name="Pruning")),
    "certification": ({"name": "First Aid"}, Certification(name="First Aid")),
    "language": ({"name": "हिन्दी"}, Language(name="हिन्दी")),
    "achievement": (
        {"name": "Best Gardener, County Fair 2021"},
        Achievement(name="Best Gardener, County Fair 2021"),
    ),
    "link": (
        {"link_kind": "github", "url": "github.com/asha"},
        Link(link_kind="github", url="https://github.com/asha"),
    ),
}
NAMED: TypeAdapter[CareerValue] = TypeAdapter(Annotated[CareerValue, Field(discriminator="kind")])


def add_path(kind: str) -> str:
    return f"{PATH}/add/{kind}"


async def facts_of(database: Database, account_id: UUID) -> tuple[Fact, ...]:
    facts = await read_facts_including_unconfirmed(account_id, database=database)
    return tuple(fact for fact in facts if fact.value.kind in CAREER_KINDS)


async def values_of(database: Database, account_id: UUID) -> list[CareerValue]:
    facts = sorted(await facts_of(database, account_id), key=lambda fact: fact.id)
    return [
        fact.value
        for fact in facts
        if isinstance(
            fact.value, Job | Education | Skill | Certification | Language | Achievement | Link
        )
    ]


async def open_form(client: httpx2.AsyncClient, kind: str) -> dict[str, str]:
    response = await client.get(add_path(kind))
    assert response.status_code == 200
    return filled(response.text)


async def send(
    client: httpx2.AsyncClient, token: str, kind: str, fields: dict[str, str]
) -> httpx2.Response:
    return await client.post(add_path(kind), data={**fields, "csrf_token": token})


async def add(
    client: httpx2.AsyncClient, token: str, kind: str, typed: dict[str, str]
) -> httpx2.Response:
    return await send(client, token, kind, await open_form(client, kind) | typed)


def message_of(page: str) -> str:
    said = page[page.index('id="said"') :]
    text = re.sub(r"<[^>]+>", "", said[said.index("<p>") : said.index("</p>")])
    return " ".join(text.split())


async def landing(client: httpx2.AsyncClient, response: httpx2.Response) -> str:
    assert response.status_code == 303, response.text
    assert ADDED_PATH.fullmatch(response.headers["location"])
    return (await client.get(response.headers["location"])).text


async def settled_account(app: RunningApp) -> UUID:
    await app.complete_setup()
    return await account_of(app)


@pytest.mark.parametrize("kind", CAREER_KINDS)
async def test_each_kind_is_added_and_counts_as_confirmed(
    app: RunningApp, database: Database, kind: CareerKind
) -> None:
    account_id = await settled_account(app)
    typed, value = TYPED[kind]
    async with app.signed_in_client() as (client, token):
        page = await landing(client, await add(client, token, kind, typed))

    [fact] = await facts_of(database, account_id)
    assert (fact.value, fact.source, fact.evidence) == (value, "user", None)
    assert fact.confirmed_at is not None
    assert message_of(page).startswith("Added and confirmed ")
    assert element(page, "add-again").attributes["href"] == add_path(kind)
    assert element(page, f"fact-{fact.id}-state")
    assert element(page, "check-continue")


async def test_a_profile_with_nothing_offers_to_add_each_kind(app: RunningApp) -> None:
    await settled_account(app)
    async with app.signed_in_client() as (client, _):
        page = (await client.get(PATH)).text

    links = [element(page, f"add-{kind}").attributes["href"] for kind in CAREER_KINDS]
    assert links == [add_path(kind) for kind in CAREER_KINDS]
    assert element(page, "check-resume")


@pytest.mark.parametrize(
    ("kind", "typed", "refusal"),
    [
        ("job", {"location": "Pune"}, NO_NAME["job"]),
        ("education", {"result": "91%"}, NO_NAME["education"]),
        ("link", {"link_kind": "github"}, ("url", NO_ADDRESS)),
        ("skill", {"name": " \r\n - \r\n,, ;\r\n"}, ("name", NO_NAME_GIVEN)),
        ("certification", {"name": ""}, ("name", NO_NAME_GIVEN)),
    ],
)
async def test_what_is_refused_is_said_at_its_field_and_kept(
    app: RunningApp,
    database: Database,
    kind: str,
    typed: dict[str, str],
    refusal: tuple[str, str],
) -> None:
    account_id = await settled_account(app)
    field, words = refusal
    async with app.signed_in_client() as (client, token):
        fields = await open_form(client, kind) | typed
        response = await send(client, token, kind, fields)

    assert response.status_code == 422
    assert words in response.text
    assert element(response.text, f"{field}-error")
    assert filled(response.text) == fields
    assert await facts_of(database, account_id) == ()


async def test_several_skills_are_taken_one_on_each_line_or_between_commas(
    app: RunningApp, database: Database
) -> None:
    account_id = await settled_account(app)
    typed = (
        "Python, Django; SQL\r\n\r\n- Pruning\r\n• Grafting\r\n2. 3D modelling\r\n"
        "AWS (EC2, S3)\r\nمدير، محاسب\r\n<b>Bold</b>\r\npython,\r\n-ism"
    )
    async with app.signed_in_client() as (client, token):
        page = await landing(client, await add(client, token, "skill", {"name": typed}))

    names = [
        "Python",
        "Django",
        "SQL",
        "Pruning",
        "Grafting",
        "3D modelling",
        "AWS (EC2, S3)",
        "مدير",
        "محاسب",
        "<b>Bold</b>",
        "-ism",
    ]
    assert await values_of(database, account_id) == [Skill(name=name) for name in names]
    assert message_of(page) == "Added and confirmed 11 skills. Add more skills"
    assert "<b>Bold</b>" not in page


async def test_a_long_achievement_with_commas_stays_one(
    app: RunningApp, database: Database
) -> None:
    account_id = await settled_account(app)
    longest = "Best Gardener, Baker, Beekeeper".ljust(500, "!")
    async with app.signed_in_client() as (client, token):
        typed = {"name": f"- {longest}\r\nBest Hive"}
        await landing(client, await add(client, token, "achievement", typed))
        refused = await add(client, token, "achievement", {"name": f"{longest}!"})

    assert await values_of(database, account_id) == [
        Achievement(name=longest),
        Achievement(name="Best Hive"),
    ]
    assert refused.status_code == 422
    assert "500 characters" in refused.text


async def test_a_course_keeps_the_comma_in_its_name(app: RunningApp, database: Database) -> None:
    account_id = await settled_account(app)
    typed = "Certified Arborist, Level 2\r\nFirst Aid"
    async with app.signed_in_client() as (client, token):
        await add(client, token, "certification", {"name": typed})

    assert await values_of(database, account_id) == [
        Certification(name="Certified Arborist, Level 2"),
        Certification(name="First Aid"),
    ]


async def test_each_wrong_line_is_named_and_nothing_is_saved(
    app: RunningApp, database: Database
) -> None:
    account_id = await settled_account(app)
    typed = f"Pruning\r\n{'x' * 300}\r\nGrafting, !!!"
    async with app.signed_in_client() as (client, token):
        response = await add(client, token, "skill", {"name": typed})

    assert response.status_code == 422
    assert "Line 2 of your skills" in response.text
    assert "is longer than 100 characters" in response.text
    assert "Line 3 of your skills" in response.text
    assert "has no letters" in response.text
    assert filled(response.text)["name"] == typed
    assert await facts_of(database, account_id) == ()


@pytest.mark.parametrize(
    "typed",
    [
        "\r\n".join(f"Skill {number}" for number in range(500)),
        ", ".join(f"Skill {number}" for number in range(NAMES_PER_FORM_MAX + 1)),
        "माली" * 25 * NAMES_PER_FORM_MAX + "\r\nx" * NAMES_PER_FORM_MAX,
    ],
)
async def test_one_form_takes_only_so_many(app: RunningApp, database: Database, typed: str) -> None:
    account_id = await settled_account(app)
    async with app.signed_in_client() as (client, token):
        response = await add(client, token, "skill", {"name": typed})

    assert response.status_code == 422
    assert f"Enter no more than {NAMES_PER_FORM_MAX} skills at a time." in response.text
    assert filled(response.text)["name"] == typed
    assert await facts_of(database, account_id) == ()


async def test_the_longest_names_of_a_full_form_are_received(
    app: RunningApp, database: Database
) -> None:
    account_id = await settled_account(app)
    typed = "\r\n".join(f"{'क' * 195}{number:05}" for number in range(NAMES_PER_FORM_MAX))
    async with app.signed_in_client() as (client, token):
        await landing(client, await add(client, token, "certification", {"name": typed}))

    assert len(await facts_of(database, account_id)) == NAMES_PER_FORM_MAX


async def test_what_was_there_is_named_and_the_rest_is_added(
    app: RunningApp, database: Database
) -> None:
    account_id = await settled_account(app)
    async with app.signed_in_client() as (client, token):
        await add(client, token, "skill", {"name": "Pruning\r\nGrafting"})
        response = await add(client, token, "skill", {"name": "PRUNING, Budding, grafting"})
        page = await landing(client, response)

    assert await values_of(database, account_id) == [
        Skill(name=name) for name in ("Pruning", "Grafting", "Budding")
    ]
    assert message_of(page) == (
        "Added and confirmed Budding. Already on the list: Pruning, Grafting. Add more skills"
    )


async def test_only_so_many_of_what_was_there_are_named(
    app: RunningApp, database: Database
) -> None:
    await settled_account(app)
    async with app.signed_in_client() as (client, token):
        await add(client, token, "skill", {"name": "A1, B1, C1, D1"})
        response = await add(client, token, "skill", {"name": "A1, B1, C1, D1, E1, F1"})
        page = await landing(client, response)

    assert message_of(page) == (
        "Added and confirmed 2 skills. Already on the list: A1, B1, C1 and others. Add more skills"
    )
    assert len(parse_qs(urlsplit(response.headers["location"]).query)["had"]) == 3


@pytest.mark.parametrize("kind", CAREER_KINDS)
async def test_the_same_form_sent_again_answers_as_it_did_and_adds_nothing(
    app: RunningApp, database: Database, kind: CareerKind
) -> None:
    account_id = await settled_account(app)
    async with app.signed_in_client() as (client, token):
        fields = await open_form(client, kind) | TYPED[kind][0]
        first = await send(client, token, kind, fields)
        again = await send(client, token, kind, fields)

    assert first.status_code == again.status_code == 303
    assert first.headers["location"] == again.headers["location"]
    assert len(await facts_of(database, account_id)) == 1


@pytest.mark.parametrize("kind", ["job", "education", "skill"])
async def test_two_presses_at_once_add_one_entry(
    app: RunningApp, database: Database, kind: CareerKind
) -> None:
    account_id = await settled_account(app)
    async with app.signed_in_client() as (client, token):
        fields = await open_form(client, kind) | TYPED[kind][0]
        answers = await asyncio.gather(*(send(client, token, kind, fields) for _ in range(5)))

    assert [answer.status_code for answer in answers] == [303] * 5
    assert len({answer.headers["location"] for answer in answers}) == 1
    assert len(await facts_of(database, account_id)) == 1


@pytest.mark.parametrize("kind", CAREER_KINDS)
async def test_what_was_there_when_the_form_was_opened_is_not_added_again(
    app: RunningApp, database: Database, kind: CareerKind
) -> None:
    account_id = await settled_account(app)
    async with app.signed_in_client() as (client, token):
        await add(client, token, kind, TYPED[kind][0])
        [before] = await facts_of(database, account_id)
        response = await add(client, token, kind, TYPED[kind][0])

    assert response.status_code == 422
    assert ALREADY_HAS in response.text
    assert element(response.text, "see-existing").attributes["href"] == f"{PATH}#fact-{before.id}"
    assert await facts_of(database, account_id) == (before,)


async def test_jobs_that_differ_in_anything_are_two(app: RunningApp, database: Database) -> None:
    account_id = await settled_account(app)
    job = {"title": "Gardener", "employer": "Orchard Works"}
    async with app.signed_in_client() as (client, token):
        await add(client, token, "job", job)
        await add(client, token, "job", job | {"start_year": "2020"})

    assert len(await facts_of(database, account_id)) == 2


async def test_a_name_that_still_waits_is_not_confirmed_by_adding_it(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database, checked(skills=(skill("Pruning"),)))
    [waiting] = await facts_of(database, account_id)
    async with app.signed_in_client() as (client, token):
        response = await add(client, token, "skill", {"name": "pruning"})
        several = await add(client, token, "skill", {"name": "pruning, Pruning, Budding"})
        page = await landing(client, several)

    assert response.status_code == 422
    assert WAITS_ON_THE_LIST in response.text
    assert element(response.text, "see-existing").attributes["href"] == f"{PATH}#fact-{waiting.id}"
    assert "Already on the list: Pruning." in message_of(page)
    facts = await facts_of(database, account_id)
    assert next(fact for fact in facts if fact.id == waiting.id) == waiting


async def test_several_that_were_all_there_save_nothing(
    app: RunningApp, database: Database
) -> None:
    account_id = await settled_account(app)
    async with app.signed_in_client() as (client, token):
        await add(client, token, "skill", {"name": "Pruning, Grafting"})
        response = await add(client, token, "skill", {"name": "grafting\r\nPruning"})

    assert response.status_code == 422
    assert ALL_ON_THE_LIST in response.text
    assert len(await facts_of(database, account_id)) == 2


@pytest.mark.parametrize("kind", CAREER_KINDS)
async def test_a_full_kind_takes_no_more(
    app: RunningApp, database: Database, kind: CareerKind
) -> None:
    account_id = await settled_account(app)
    at_most = CAREER_FACTS_MAX[kind]
    values = [numbered(kind, number) for number in range(at_most)]
    await add_facts(account_id, values, since=None, database=database)
    async with app.signed_in_client() as (client, token):
        response = await add(client, token, kind, TYPED[kind][0])

    assert response.status_code == 422
    assert full_sentence(kind, at_most, at_most) in response.text
    assert len(await facts_of(database, account_id)) == at_most


def numbered(kind: CareerKind, number: int) -> CareerValue:
    name = f"Entry {number}"
    match kind:
        case "job":
            return Job(title=name)
        case "education":
            return Education(degree=name)
        case "link":
            return Link(link_kind="other", url=f"example.com/{number}")
        case _:
            return NAMED.validate_python({"kind": kind, "name": name})


async def test_several_that_do_not_all_fit_are_all_left_out(
    app: RunningApp, database: Database
) -> None:
    account_id = await settled_account(app)
    at_most = CAREER_FACTS_MAX["language"]
    values = [numbered("language", number) for number in range(at_most - 2)]
    await add_facts(account_id, values, since=None, database=database)
    async with app.signed_in_client() as (client, token):
        response = await add(client, token, "language", {"name": "Hindi, Marathi, Urdu"})

    assert response.status_code == 422
    assert "so there is room for only 2 more." in response.text
    assert len(await facts_of(database, account_id)) == at_most - 2


async def test_an_added_skill_and_job_are_not_offered_again_by_a_new_reading(
    app: RunningApp, database: Database
) -> None:
    account_id = await settled_account(app)
    async with app.signed_in_client() as (client, token):
        await add(client, token, "skill", {"name": "Pruning"})
        await add(client, token, "job", {"title": "Gardener", "employer": "Orchard Works"})
    added = await facts_of(database, account_id)

    await read(
        database,
        account_id,
        checked(
            experience=(employment("Orchard Works", position("Gardener", start=2020)),),
            skills=(skill("pruning"), skill("Grafting")),
        ),
    )

    facts = await facts_of(database, account_id)
    offered = [fact for fact in facts if fact not in added]
    assert {(fact.value.kind, fact.doubts) for fact in offered} == {
        ("skill", ()),
        ("job", (Doubt.LIKE_A_CONFIRMED_JOB,)),
    }
    assert Skill(name="pruning") not in [fact.value for fact in offered]


@pytest.mark.parametrize("kind", ["nothing", "full_name", "correct", "confirm", "remove"])
async def test_a_kind_that_cannot_be_added_is_no_page(
    app: RunningApp, database: Database, kind: str
) -> None:
    account_id = await settled_account(app)
    async with app.signed_in_client() as (client, token):
        shown = await client.get(add_path(kind))
        sent = await send(client, token, kind, {"name": "Pruning"})

    assert shown.status_code == sent.status_code == 404
    assert await facts_of(database, account_id) == ()


async def test_the_kind_is_that_of_the_address(app: RunningApp, database: Database) -> None:
    account_id = await settled_account(app)
    async with app.signed_in_client() as (client, token):
        await send(client, token, "skill", {"kind": "language", "name": "Pruning"})

    assert await values_of(database, account_id) == [Skill(name="Pruning")]


async def test_adding_needs_the_token_of_the_session(app: RunningApp, database: Database) -> None:
    account_id = await settled_account(app)
    async with app.signed_in_client() as (client, _):
        response = await send(client, "forged", "skill", {"name": "Pruning"})

    assert response.status_code == 403
    assert await facts_of(database, account_id) == ()


@pytest.mark.parametrize(
    "query",
    [
        "said=added&of={missing}&at={missing}",
        "said=added&of={waiting}",
        "said=added&of={added}&had={missing}",
        "said=added",
    ],
)
async def test_an_address_cannot_claim_that_something_was_added(
    app: RunningApp, database: Database, query: str
) -> None:
    account_id = await a_read_resume(app, database, checked(skills=(skill("Pruning"),)))
    [waiting] = await facts_of(database, account_id)
    async with app.signed_in_client() as (client, token):
        await add(client, token, "skill", {"name": "Grafting"})
        added = next(fact for fact in await facts_of(database, account_id) if fact != waiting)
        address = query.format(missing=uuid4(), waiting=waiting.id, added=added.id)
        page = (await client.get(f"{PATH}?{address}")).text

    assert "said" not in [item.attributes.get("id") for item in elements(page)]


async def test_no_log_line_or_address_holds_what_was_typed(
    app: RunningApp, caplog: pytest.LogCaptureFixture
) -> None:
    await settled_account(app)
    caplog.set_level(logging.DEBUG)
    async with app.signed_in_client() as (client, token):
        first = await add(client, token, "skill", {"name": "Quillmarker"})
        second = await add(client, token, "skill", {"name": "Quillmarker, Zebulon"})
        await add(client, token, "job", {"title": "Quillmarker " * 40})

    assert "Quillmarker" not in caplog.text
    assert "Zebulon" not in caplog.text
    for response in (first, second):
        assert "Quillmarker" not in response.headers["location"]


async def test_what_two_forms_share_is_said_with_what_the_later_one_adds(
    app: RunningApp, database: Database
) -> None:
    account_id = await settled_account(app)
    async with app.signed_in_client() as (client, token):
        one_tab = await open_form(client, "skill") | {"name": "Pruning"}
        other_tab = await open_form(client, "skill") | {"name": "Pruning, Grafting"}
        await send(client, token, "skill", one_tab)
        page = await landing(client, await send(client, token, "skill", other_tab))

    assert len(await facts_of(database, account_id)) == 2
    assert message_of(page) == "Added and confirmed Grafting. Add more skills"


async def test_a_reading_that_offers_it_while_the_form_is_open_does_not_count_as_added(
    app: RunningApp, database: Database
) -> None:
    account_id = await settled_account(app)
    async with app.signed_in_client() as (client, token):
        fields = await open_form(client, "skill")
        await read(database, account_id, checked(skills=(skill("Pruning"),)))
        response = await send(client, token, "skill", fields | {"name": "Pruning"})

    assert response.status_code == 422
    assert WAITS_ON_THE_LIST in response.text
    [fact] = await facts_of(database, account_id)
    assert fact.confirmed_at is None


async def test_another_spelling_from_a_second_tab_is_told_it_is_there(
    app: RunningApp, database: Database
) -> None:
    account_id = await settled_account(app)
    async with app.signed_in_client() as (client, token):
        first_tab = await open_form(client, "skill")
        second_tab = await open_form(client, "skill")
        await send(client, token, "skill", first_tab | {"name": "Pruning"})
        response = await send(client, token, "skill", second_tab | {"name": "pruning"})

    assert response.status_code == 422
    assert ALREADY_HAS in response.text
    assert await values_of(database, account_id) == [Skill(name="Pruning")]


async def test_what_a_request_stores_is_added_whatever_the_form_says_it_had(
    app: RunningApp, database: Database
) -> None:
    account_id = await settled_account(app)
    async with app.signed_in_client() as (client, token):
        fields = await open_form(client, "skill")
        later = {"name": "Pruning", "since": "ffffffff-ffff-7fff-bfff-ffffffffffff"}
        await landing(client, await send(client, token, "skill", fields | later))

    assert await values_of(database, account_id) == [Skill(name="Pruning")]


@pytest.mark.parametrize(
    ("kind", "typed", "left_out"),
    [
        (
            "job",
            {"title": "Gardener", "start_year": "2020"},
            ("employer", "location", "end", "current", "highlights"),
        ),
        ("education", {"degree": "BSc"}, ("institution", "field", "start", "end", "result")),
    ],
)
async def test_a_stored_value_that_leaves_out_its_defaults_is_the_same_one(
    app: RunningApp,
    database: Database,
    kind: CareerKind,
    typed: dict[str, str],
    left_out: tuple[str, ...],
) -> None:
    account_id = await settled_account(app)
    async with app.signed_in_client() as (client, token):
        await add(client, token, kind, typed)
        async with database.unit_of_work() as session:
            await session.execute(
                update(ProfileFactRecord)
                .where(ProfileFactRecord.kind == kind)
                .values(value=ProfileFactRecord.value.op("-")(array(left_out)))
            )
        [before] = await facts_of(database, account_id)
        response = await add(client, token, kind, typed)

    assert response.status_code == 422
    assert ALREADY_HAS in response.text
    assert await facts_of(database, account_id) == (before,)


async def test_a_kind_that_a_reading_overfilled_says_how_many_must_go(
    app: RunningApp, database: Database
) -> None:
    account_id = await settled_account(app)
    at_most = CAREER_FACTS_MAX["language"]
    spoken = tuple(named(f"Tongue {number}") for number in range(at_most + 2))
    await read(database, account_id, checked(languages=spoken))
    async with app.signed_in_client() as (client, token):
        response = await add(client, token, "language", {"name": "Hindi"})

    assert response.status_code == 422
    assert f"now has {at_most + 2}. Remove 3 before you add another." in response.text


@pytest.mark.parametrize("kind", ["skill", "language"])
async def test_a_pasted_list_is_parted_at_its_signs(
    app: RunningApp, database: Database, kind: CareerKind
) -> None:
    account_id = await settled_account(app)
    typed = (
        "Python | Django | SQL\r\nFlask \u2022 Redis\r\nGit\tDocker\r\n1.Kafka\r\n2)celery\r\n"
        "\u00b7 Dot\r\n\u2014 Dash\r\n3. Nginx\r\n3.js, 2.5D animation, Node.js, scikit-learn"
    )
    async with app.signed_in_client() as (client, token):
        await landing(client, await add(client, token, kind, {"name": typed}))

    stored = await values_of(database, account_id)
    assert [value.name for value in stored if isinstance(value, Skill | Language)] == [
        "Python",
        "Django",
        "SQL",
        "Flask",
        "Redis",
        "Git",
        "Docker",
        "Kafka",
        "celery",
        "Dot",
        "Dash",
        "Nginx",
        "3.js",
        "2.5D animation",
        "Node.js",
        "scikit-learn",
    ]


@pytest.mark.parametrize("kind", ["skill", "certification", "language", "achievement"])
async def test_what_a_job_asks_for_is_filled_in_and_not_saved(
    app: RunningApp, database: Database, kind: str
) -> None:
    await app.complete_setup()
    async with app.signed_in_client() as (client, _):
        response = await client.get(add_path(kind), params={"name": 'C++ "x" <b>\u202e'})

    assert response.status_code == 200
    assert "C++ &#34;x&#34; &lt;b&gt;" in response.text
    assert "\u202e" not in response.text
    assert await facts_of(database, await account_of(app)) == ()


async def test_a_name_too_long_to_fill_in_is_refused(app: RunningApp) -> None:
    await app.complete_setup()
    async with app.signed_in_client() as (client, _):
        response = await client.get(add_path("skill"), params={"name": "x" * 201})

    assert response.status_code == 422
