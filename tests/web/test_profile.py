import re

import httpx2
import pytest

from applywell.db.connection import Database
from applywell.schemas.career import Skill
from applywell.schemas.profile import ConfirmedFact, FullName, Market, Markets, WorkEligibility
from applywell.services.profile import (
    add_facts,
    read_confirmed_facts,
    save_job_preferences,
    save_user_fact,
    save_work_eligibility,
)
from tests.db.test_resume_facts import read, upload
from tests.services.checked_resumes import checked, skill
from tests.web.conftest import EMAIL, RunningApp
from tests.web.markup import element, elements
from tests.web.resume_uploads import CONTENT_TYPE, HTMX, PDF, form_body, resume_part
from tests.web.test_account_isolation import OTHER_EMAIL
from tests.web.test_jobs import PREFERENCES
from tests.web.test_setup import TYPED
from tests.web.test_setup_job_preferences import ANSWERS as PREFERENCE_ANSWERS

PATH = "/profile"
BASICS_PATH = "/profile/basics"
WORK_PATH = "/profile/work-eligibility"
RESUME_PATH = "/profile/resume"
PREFERENCES_PATH = "/profile/job-preferences"
INDIA = WorkEligibility.for_market("india", authorized=True, needs_sponsorship=False)
CHANGES = {
    "change-basics": BASICS_PATH,
    "change-resume": RESUME_PATH,
    "change-work-eligibility": WORK_PATH,
    "change-job-preferences": PREFERENCES_PATH,
    "change-career": "/profile/check",
    "change-skills": "/profile/skills",
}


def change_links(page: str) -> dict[str, str | None]:
    return {
        identifier: item.attributes.get("href")
        for item in elements(page)
        if (identifier := item.attributes.get("id") or "").startswith("change-")
    }


def words(page: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", page).split())


async def profile(app: RunningApp, path: str = PATH) -> str:
    async with app.signed_in_client() as (client, _):
        return (await client.get(path)).text


async def confirmed(app: RunningApp, email: str = EMAIL) -> tuple[ConfirmedFact, ...]:
    account_id = await app.create_account(email)
    return await read_confirmed_facts(account_id, database=app.context.database)


async def post(
    client: httpx2.AsyncClient, token: str, path: str, answers: dict[str, object]
) -> httpx2.Response:
    return await client.post(path, data={**answers, "csrf_token": token})


async def test_a_new_person_sees_what_is_missing_and_where_to_add_it(app: RunningApp) -> None:
    await app.create_account()
    page = await profile(app)

    # Work permission is asked for each country, so there is nothing to answer before one is chosen.
    assert change_links(page) == {key: path for key, path in CHANGES.items() if path != WORK_PATH}
    shown = words(page)
    assert shown.count("Not given yet") == 4
    assert "Choose the countries to look for jobs in first" in shown
    assert "does not know yet which jobs to look for" in shown


async def test_every_answer_given_at_setup_is_shown_with_a_way_to_change_it(
    app: RunningApp, database: Database
) -> None:
    await app.complete_basics()
    account_id = await app.create_account()
    await save_work_eligibility(account_id, [INDIA], database=database)
    await save_job_preferences(
        account_id,
        PREFERENCES.model_copy(
            update={"roles": ("Beekeeper", "Baker, night shift"), "companies_to_avoid": ()}
        ),
        database=database,
    )
    await add_facts(account_id, [Skill(name="Pruning")], since=None, database=database)
    page = await profile(app)

    assert change_links(page) == CHANGES
    shown = words(page)
    for said in (
        "Asha Testwell",
        "Pune, India",
        "+91 98765 43210",
        "Countries to look for jobs in India",
        "Allowed to work there now Needs no sponsorship",
        "Beekeeper Baker, night shift",
        "Companies to avoid None",
        "1 skill.",
    ):
        assert said in shown
    assert "Not given yet" not in shown
    assert "Not answered yet" not in shown


async def test_the_menu_leads_to_the_profile_and_marks_every_page_of_it(app: RunningApp) -> None:
    await app.complete_setup()
    async with app.signed_in_client() as (client, _):
        overview = (await client.get("/")).text
        pages = [(await client.get(path)).text for path in (PATH, BASICS_PATH, "/profile/check")]

    assert PATH in [item.attributes.get("href") for item in elements(overview)]
    for page in pages:
        [current] = [item for item in elements(page) if "aria-current" in item.attributes]
        assert current.attributes["href"] == PATH


@pytest.mark.parametrize("path", [BASICS_PATH, WORK_PATH, PREFERENCES_PATH])
async def test_a_change_has_no_steps_and_can_be_left(app: RunningApp, path: str) -> None:
    await app.complete_basics()
    page = await profile(app, path)

    shown = words(page)
    assert "step" not in shown
    assert "Skip for now" not in shown
    assert "Save and continue" not in shown
    [form] = [
        item
        for item in elements(page)
        if item.tag == "form" and "form" in _classes(item.attributes)
    ]
    assert form.attributes["action"] == path
    [cancel] = [
        item
        for item in elements(page)
        if item.tag == "a" and "button--secondary" in _classes(item.attributes)
    ]
    assert cancel.attributes["href"] == PATH


def _classes(attributes: dict[str, str | None]) -> list[str]:
    return (attributes.get("class") or "").split()


async def test_a_changed_answer_is_saved_and_shown_on_the_profile(app: RunningApp) -> None:
    await app.complete_setup()
    async with app.signed_in_client() as (client, token):
        changes: list[tuple[str, dict[str, object], str]] = [
            (BASICS_PATH, {**TYPED, "markets": ["india"]}, "Your details are saved."),
            (
                WORK_PATH,
                {"india_authorized": "no", "india_sponsorship": "yes"},
                "Your work permission is saved.",
            ),
            (PREFERENCES_PATH, PREFERENCE_ANSWERS, "The jobs you want are saved."),
        ]
        landed = []
        for path, answers, _ in changes:
            saved = await post(client, token, path, answers)
            assert saved.status_code == 303
            assert saved.headers["location"].startswith(f"{PATH}?saved=")
            landed.append(words((await client.get(saved.headers["location"])).text))

    for shown, (_, _, notice) in zip(landed, changes, strict=True):
        assert notice in shown
    assert "Meera Inventedson" in landed[-1]
    assert "Not allowed to work there now Needs visa sponsorship" in landed[-1]
    assert "Glassblower" in landed[-1]


async def test_an_added_country_asks_for_work_permission_before_the_profile(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    account_id = await app.create_account()
    await save_work_eligibility(account_id, [INDIA], database=database)
    async with app.signed_in_client() as (client, token):
        saved = await post(client, token, BASICS_PATH, {**TYPED, "markets": ["india", "us"]})
        asked = words((await client.get(saved.headers["location"])).text)
        answered = await post(
            client,
            token,
            WORK_PATH,
            {
                "india_authorized": "yes",
                "india_sponsorship": "no",
                "us_authorized": "no",
                "us_sponsorship": "yes",
            },
        )
        again = await post(client, token, BASICS_PATH, {**TYPED, "markets": ["india", "us"]})

    assert saved.headers["location"] == f"{WORK_PATH}?saved=basics"
    assert "Your details are saved." in asked
    assert answered.headers["location"] == f"{PATH}?saved=work-eligibility"
    assert again.headers["location"] == f"{PATH}?saved=basics"


async def test_a_country_taken_away_is_no_longer_asked_about(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    account_id = await app.create_account()
    both: frozenset[Market] = frozenset({"india", "us"})
    await save_user_fact(account_id, Markets(markets=both), database=database)
    async with app.signed_in_client() as (client, token):
        before = words((await client.get(PATH)).text)
        saved = await post(client, token, BASICS_PATH, {**TYPED, "markets": ["india"]})
        after = words((await client.get(saved.headers["location"])).text)

    assert "United States" in before
    assert "United States" not in after


async def test_a_refused_change_keeps_what_was_typed_and_saves_nothing(app: RunningApp) -> None:
    await app.complete_setup()
    before = await confirmed(app)
    async with app.signed_in_client() as (client, token):
        answer = await post(client, token, BASICS_PATH, {**TYPED, "city": "", "markets": []})

    assert answer.status_code == 422
    assert element(answer.text, "full_name").attributes["value"] == TYPED["full_name"]
    assert element(answer.text, "basics-form").attributes["action"] == BASICS_PATH
    assert await confirmed(app) == before


async def test_work_permission_without_a_country_leads_back_to_the_profile(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, _):
        answer = await client.get(WORK_PATH)

    assert (answer.status_code, answer.headers["location"]) == (303, PATH)


@pytest.mark.parametrize("live", [True, False])
async def test_a_resume_sent_from_the_profile_leads_back_there(app: RunningApp, live: bool) -> None:
    await app.complete_setup()
    async with app.signed_in_client() as (client, token):
        before = (await client.get(RESUME_PATH)).text
        sent = await client.post(
            RESUME_PATH,
            content=form_body(token, resume_part(PDF, "Meera.pdf")),
            headers={"Content-Type": CONTENT_TYPE, **(HTMX if live else {})},
        )
        landed = words((await client.get(PATH)).text)
        stored = (await client.get(RESUME_PATH)).text

    assert "Skip for now" not in before
    assert "continue" not in words(before)
    assert (sent.status_code, sent.headers["HX-Redirect" if live else "location"]) == (
        204 if live else 303,
        f"{PATH}?saved=resume",
    )
    assert "Meera.pdf" in landed
    assert "Waiting to be read." in landed
    assert 'id="resume-continue"' not in stored
    assert f'back-link" href="{PATH}"' in stored
    for identifier, path in (("resume-form", ""), ("resume-remove-form", "/remove")):
        assert element(stored, identifier).attributes["action"] == f"{RESUME_PATH}{path}"
    assert element(stored, "resume-news").attributes["hx-get"] == f"{RESUME_PATH}/stored"


async def test_a_removed_resume_stays_on_the_page_of_the_profile(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    stored = await upload(database, await app.create_account())
    newer = await upload(database, await app.create_account(), version=2)
    async with app.signed_in_client() as (client, token):
        replaced = await post(client, token, f"{RESUME_PATH}/remove", {"resume_id": str(stored)})
        removed = await post(client, token, f"{RESUME_PATH}/remove", {"resume_id": str(newer)})
        update = (await client.get(f"{RESUME_PATH}/stored", params={"shown": "true"})).text

    assert removed.headers["location"] == RESUME_PATH
    assert replaced.headers["location"] == f"{RESUME_PATH}?notice=not_removed"
    assert "Skip for now" not in update


async def test_what_was_read_and_waits_is_named_and_leads_to_the_check(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    await read(
        database, await app.create_account(), checked(skills=(skill("Pruning"), skill("Grafting")))
    )
    page = await profile(app, "/profile/parts")

    assert "2 things wait for you to check, read from your resume." in words(page)
    assert "skill" not in words(page).split("Experience, education and skills")[1]
    assert "Check what was read" in words(page)


async def test_an_unknown_saved_name_says_nothing(app: RunningApp) -> None:
    await app.complete_setup()
    page = await profile(app, f"{PATH}?saved=<b>everything</b>")

    assert "saved" not in words(page)
    assert "everything" not in page


async def test_one_person_never_sees_the_profile_of_another(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    other = await app.create_account(OTHER_EMAIL)
    await save_user_fact(other, FullName(name="Zebulon Quillfeather"), database=database)

    assert "Quillfeather" not in await profile(app)


@pytest.mark.parametrize("path", [PATH, "/profile/parts", BASICS_PATH, RESUME_PATH])
async def test_the_profile_needs_a_session(app: RunningApp, path: str) -> None:
    async with app.client() as client:
        answer = await client.get(path)

    assert (answer.status_code, answer.headers["location"]) == (303, "/login")


@pytest.mark.parametrize("step", ["resume", "work-eligibility", "job-preferences"])
async def test_nothing_can_be_skipped_from_the_profile(app: RunningApp, step: str) -> None:
    await app.complete_setup()
    async with app.signed_in_client() as (client, token):
        answer = await post(client, token, f"{PATH}/{step}/skip", {})

    assert answer.status_code == 404
