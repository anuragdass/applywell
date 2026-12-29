import json
from itertools import islice, product
from string import ascii_lowercase
from uuid import UUID, uuid4

import httpx2
import pytest

from applywell.db.connection import Database
from applywell.db.models import SkillPlanRecord
from applywell.schemas.career import HIGHLIGHT_MAX_LENGTH, HIGHLIGHTS_MAX_COUNT, Job, Skill
from applywell.schemas.profile import FactValue
from applywell.services import profile, skill_plans
from applywell.services.profile import (
    read_confirmed_facts,
    read_facts_including_unconfirmed,
    save_user_fact,
)
from applywell.services.skill_demand import MOST_SHOWN
from applywell.web.used_skill_form import CHOOSE_THE_JOB, JOB_IS_FULL, JOB_IS_GONE, SAY_WHAT_YOU_DID
from tests.services.requirement_fit.asking import Asks, was_read
from tests.services.test_fitting_jobs import wants
from tests.services.test_open_jobs import Job as Posting
from tests.services.test_open_jobs import add_board, add_job, days_before
from tests.web.conftest import RunningApp
from tests.web.markup import element, elements

PATH = "/profile/skills"
PLAN = f"{PATH}/plan"
ADD = f"{PATH}/add"
HTMX = {"HX-Request": "true"}
OTHER = "other@example.com"
DOCKER = Asks("skill", ("Docker",), says="You run Docker <daily>.")
WORK = Job(title="Gardener", employer="Orchard Works", highlights=("Pruned trees",))


async def read_jobs(database: Database, *jobs: tuple[Asks, ...]) -> list[UUID]:
    board_id = await add_board(database, f"board-{uuid4()}", "Example Orchard")
    ids = []
    for number, asked in enumerate(jobs):
        title = f"Gardener {number}"
        posting = Posting(description=title, markets=("india",), published=days_before(number + 1))
        ids.append(await add_job(database, board_id, title, posting))
        await was_read(database, ids[-1], *asked)
    return ids


async def plan(
    client: httpx2.AsyncClient, token: str, decided: str, name: str = "Docker", **headers: str
) -> httpx2.Response:
    fields = {"csrf_token": token, "name": name, "kind": "skill", "plan": decided}
    return await client.post(PLAN, data=fields, headers=headers)


async def add(client: httpx2.AsyncClient, token: str, **fields: str) -> httpx2.Response:
    return await client.post(ADD, data={"csrf_token": token, "name": "Docker", **fields})


async def forget_skill(database: Database, account_id: UUID) -> None:
    [skill] = [
        fact.id
        for fact in await read_confirmed_facts(account_id, database=database)
        if isinstance(fact.value, Skill)
    ]
    await profile.remove_fact(account_id, skill, database=database)


async def values(database: Database, account_id: UUID) -> list[FactValue]:
    return [fact.value for fact in await read_confirmed_facts(account_id, database=database)]


@pytest.fixture
async def account(app: RunningApp, database: Database) -> UUID:
    await app.complete_setup()
    account_id = await app.create_account()
    await wants(database, account_id, "Gardener")
    return account_id


@pytest.fixture
async def work_id(database: Database, account: UUID) -> str:
    return str((await save_user_fact(account, WORK, database=database)).id)


async def test_the_page_shows_what_jobs_ask_for_in_their_own_words(
    app: RunningApp, database: Database, account: UUID
) -> None:
    first, _ = await read_jobs(
        database,
        (DOCKER, Asks("skill", ("Welding",))),
        (Asks("skill", ("Docker",), strength="nice", others=True),),
    )
    async with app.signed_in_client() as (client, _):
        page = (await client.get(PATH)).text

    assert "Asked for by 2 of your best jobs, and 1 of them requires it." in page
    assert "You run Docker &lt;daily&gt;." in page
    assert "Something else would do in its place." in page
    assert "2 jobs that fit you best and were read in full. With more of them" in page
    assert f'href="/jobs/{first}"' in page
    assert f'href="{ADD}?name=Docker"' in page
    assert "Welding" not in page


async def test_a_certificate_or_language_is_added_where_the_others_are(
    app: RunningApp, database: Database, account: UUID
) -> None:
    asked = (Asks("certificate", ("Forklift licence",)), Asks("language", ("German",)))
    await read_jobs(database, asked, asked)
    async with app.signed_in_client() as (client, _):
        page = (await client.get(PATH)).text

    assert "/profile/check/add/certification?name=Forklift+licence" in page
    assert "/profile/check/add/language?name=German" in page


async def test_the_page_is_reached_from_the_profile_and_the_jobs(
    app: RunningApp, database: Database, account: UUID
) -> None:
    async with app.signed_in_client() as (client, _):
        without_jobs = (await client.get("/jobs")).text
        await read_jobs(database, (DOCKER,))
        pages = [(await client.get(path)).text for path in ("/profile", "/jobs")]

    assert f'href="{PATH}"' not in without_jobs
    assert all(f'href="{PATH}"' in page for page in pages)


async def test_an_empty_page_says_why(app: RunningApp, database: Database, account: UUID) -> None:
    async with app.signed_in_client() as (client, _):
        unread = (await client.get(PATH)).text
        await read_jobs(database, (DOCKER,), (Asks("skill", ("Welding",)),))
        nothing = (await client.get(PATH)).text

    assert "No job that fits you has been read in full yet" in unread
    assert "Reading jobs in full needs an AI" in unread
    assert "No two of these jobs ask for the same thing" in nothing


async def test_somebody_without_countries_is_sent_to_choose_them(app: RunningApp) -> None:
    await app.create_account()
    async with app.signed_in_client() as (client, _):
        response = await client.get(PATH)

    assert (response.status_code, response.headers["location"]) == (303, "/setup")


async def test_a_plan_is_shown_in_place_and_can_be_undone(
    app: RunningApp, database: Database, account: UUID
) -> None:
    await read_jobs(database, (DOCKER,), (DOCKER,))
    async with app.signed_in_client() as (client, token):
        learning = (await plan(client, token, "learn", **HTMX)).text
        page = (await client.get(PATH)).text
        refused = (await plan(client, token, "not_for_me", **HTMX)).text
        back = (await plan(client, token, "undecided", **HTMX)).text

    assert "On your list to learn" in learning
    assert "Asked for by 2 of your best jobs." in learning
    assert "You want to learn" in page
    assert "Asked for by several jobs" in page
    assert "Not for you" in refused
    assert "I want to learn this" in back
    ids = [
        [it.attributes["id"] for it in elements(card) if it.tag == "li" and "id" in it.attributes]
        for card in (learning, refused, back)
    ]
    assert ids[0] == ids[1] == ids[2]


async def test_an_open_page_is_told_of_other_skills_but_not_of_its_own_plans(
    app: RunningApp, database: Database, account: UUID
) -> None:
    await read_jobs(database, (DOCKER,), (DOCKER,))
    async with app.signed_in_client() as (client, token):
        shown = element((await client.get(PATH)).text, "page-news").attributes
        seen = json.loads(shown["hx-vals"] or "")
        news = shown["hx-get"] or ""
        same = await client.get(news, params=seen)
        planned = []
        for decided in ("learn", "not_for_me", "undecided"):
            await plan(client, token, decided, **HTMX)
            planned.append((await client.get(news, params=seen)).status_code)
        await save_user_fact(account, Skill(name="Docker"), database=database)
        added = await client.get(news, params=seen)

        told = await client.get(news, params=seen | {"told": "true"})
        await forget_skill(database, account)
        taken_back = await client.get(news, params=seen | {"told": "true"})

    assert told.status_code == 204
    assert (taken_back.status_code, taken_back.text.strip()) == (200, "")
    assert same.status_code == 204
    assert planned == [204, 204, 204]
    assert "This page has changed since you opened it." in added.text
    assert 'href="/profile/skills"' in added.text


async def test_a_plan_that_makes_room_for_another_skill_is_no_news(
    app: RunningApp, database: Database, account: UUID
) -> None:
    many = tuple(
        Asks("skill", (f"Gadget {first}{second}x",), says="Needed.")
        for first, second in islice(product(ascii_lowercase, repeat=2), MOST_SHOWN + 3)
    )
    await read_jobs(database, many, many)
    async with app.signed_in_client() as (client, token):
        page = (await client.get(PATH)).text
        shown = element(page, "page-news").attributes
        name = next(
            one.attributes["value"]
            for one in elements(page)
            if one.attributes.get("name") == "name"
        )
        await plan(client, token, "not_for_me", name or "", **HTMX)
        path, seen = shown["hx-get"] or "", json.loads(shown["hx-vals"] or "")
        planned = await client.get(path, params=seen)
        in_view = [one for one in many if f">{one.names[0]}<" in page]
        not_in_view = [one for one in many if one not in in_view]
        await save_user_fact(account, Skill(name=not_in_view[-1].names[0]), database=database)
        beyond = await client.get(path, params=seen)
        await save_user_fact(account, Skill(name=in_view[-1].names[0]), database=database)
        shown_before = await client.get(path, params=seen)

    assert page.count("I want to learn this") == MOST_SHOWN
    assert planned.status_code == 204
    assert beyond.status_code == 204
    assert shown_before.status_code == 200


async def test_a_plan_for_what_no_job_asks_for_can_still_be_taken_off(
    app: RunningApp, account: UUID
) -> None:
    async with app.signed_in_client() as (client, token):
        saved = await plan(client, token, "learn")
        page = (await client.get(PATH)).text
        taken_off = (await plan(client, token, "undecided", **HTMX)).text

    assert (saved.status_code, saved.headers["location"]) == (303, PATH)
    assert "None of your best jobs asks for it now." in page
    assert "Taken off the list" in taken_off


@pytest.mark.parametrize(
    "changed", [{"name": ""}, {"name": "x" * 201}, {"kind": "other"}, {"plan": "buy"}]
)
async def test_an_impossible_plan_is_refused(
    app: RunningApp, account: UUID, changed: dict[str, str]
) -> None:
    async with app.signed_in_client() as (client, token):
        fields = {"csrf_token": token, "name": "Docker", "kind": "skill", "plan": "learn"}
        response = await client.post(PLAN, data=fields | changed)

    assert response.status_code == 422


async def test_full_lists_are_explained(
    app: RunningApp, account: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(skill_plans, "PLANS_MAX", 1)
    async with app.signed_in_client() as (client, token):
        await plan(client, token, "learn")
        response = await plan(client, token, "learn", "Welding", **HTMX)

    assert response.status_code == 409
    assert "Your lists are full" in response.text


async def test_a_plan_changes_nothing_for_another_account(
    app: RunningApp, database: Database, account: UUID
) -> None:
    await app.create_account(OTHER)
    async with app.signed_in_client() as (client, token):
        await plan(client, token, "learn")
    async with app.signed_in_client(OTHER) as (client, token):
        await plan(client, token, "undecided")

    async with database.unit_of_work() as session:
        assert await session.get(SkillPlanRecord, (account, "Docker")) is not None


async def test_a_skill_is_added_with_what_was_done_with_it(
    app: RunningApp, database: Database, account: UUID, work_id: str
) -> None:
    async with app.signed_in_client() as (client, token):
        form = (await client.get(ADD, params={"name": "Docker"})).text
        sent = {"job": work_id, "did": " Ran the\r\ngreenhouse in Docker. "}
        saved = await add(client, token, **sent)
        page = (await client.get(saved.headers["location"])).text

    assert element(form, "name").attributes["value"] == "Docker"
    assert "Gardener at Orchard Works" in form
    assert "Your resume file stays as it is" in page
    found = await values(database, account)
    assert Skill(name="Docker") in found
    [job] = [value for value in found if isinstance(value, Job)]
    assert job == WORK.model_copy(
        update={"highlights": ("Pruned trees", "Ran the greenhouse in Docker.")}
    )


async def test_a_skill_alone_is_enough_and_twice_is_once(
    app: RunningApp, database: Database, account: UUID
) -> None:
    async with app.signed_in_client() as (client, token):
        form = (await client.get(ADD)).text
        answers = [await add(client, token), await add(client, token, name="docker")]

    assert "Where did you use it?" not in form
    assert [answer.status_code for answer in answers] == [303, 303]
    assert [it for it in await values(database, account) if isinstance(it, Skill)] == [
        Skill(name="Docker")
    ]


@pytest.mark.parametrize(
    "said",
    [
        ({"name": " "}, "name", "Enter the name."),
        ({"name": "x" * 101}, "name", "Use no more than 100 characters."),
        ({"did": "Ran it."}, "job", CHOOSE_THE_JOB),
        ({"job": "work"}, "did", SAY_WHAT_YOU_DID),
        ({"job": str(uuid4()), "did": "Ran it."}, "job", JOB_IS_GONE),
        ({"job": "work", "did": "x" * (HIGHLIGHT_MAX_LENGTH + 1)}, "did", "2,000 characters"),
        ({"job": "work", "did": "..."}, "did", "at least one letter or number"),
        ({"job": "work", "did": "a\ue000\U000e0080b\u0378"}, "did", "cannot be saved"),
    ],
)
async def test_what_is_wrong_is_said_at_its_field_and_nothing_is_saved(
    app: RunningApp,
    database: Database,
    work_id: str,
    said: tuple[dict[str, str], str, str],
) -> None:
    fields, at, words = said
    typed = {name: work_id if value == "work" else value for name, value in fields.items()}
    async with app.signed_in_client() as (client, token):
        response = await add(client, token, **typed)

    assert response.status_code == 422
    assert words in response.text
    assert element(response.text, at).attributes["aria-invalid"] == "true"
    if "did" in typed and at != "did":
        assert typed["did"] in response.text


async def test_a_full_profile_or_job_is_explained(
    app: RunningApp, database: Database, account: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    points = tuple(f"Point {number}" for number in range(HIGHLIGHTS_MAX_COUNT))
    full = WORK.model_copy(update={"highlights": points})
    job_id = str((await save_user_fact(account, full, database=database)).id)
    async with app.signed_in_client() as (client, token):
        full_job = await add(client, token, job=job_id, did="One more.")
        monkeypatch.setattr(profile, "CAREER_FACTS_MAX", {"skill": 0})
        full_profile = await add(client, token)

    assert JOB_IS_FULL in full_job.text
    assert "Your profile holds 0 skills at most" in full_profile.text
    facts = await read_facts_including_unconfirmed(account, database=database)
    assert not any(isinstance(fact.value, Skill) for fact in facts)
