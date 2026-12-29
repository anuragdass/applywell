from collections.abc import Awaitable, Callable
from uuid import uuid4

import httpx2
import pytest
from playwright.async_api import Browser, Route, expect
from sqlalchemy import func, update

from applywell.config import Settings
from applywell.db.applications import list_wanted
from applywell.db.connection import Database
from applywell.db.models import ApplicationRecord
from applywell.schemas.application_answers import Answered
from applywell.schemas.applications import WantedJob
from applywell.schemas.career import Skill
from applywell.schemas.profile import Residence, WorkEligibility
from applywell.services.applications import (
    list_with_one_read,
    read_application,
    record_applied_by_hand,
    view_application,
)
from applywell.services.job_decisions import decide_on_job
from applywell.services.profile import save_job_preferences, save_user_fact
from applywell.web.application_form import field_name
from tests.db.test_resume_facts import upload
from tests.graphs.test_application import EMAIL, LIVES, NEAR, ai, prepare, state
from tests.services.application_answers.test_by_model import drafted, reviewed, text
from tests.services.emailing import Mailing, mailing
from tests.services.resume_facts.fake_model import UseModel
from tests.web.conftest import RunningApp, after_the_quiet_moment, at_rest
from tests.web.markup import elements
from tests.web.test_applications import (
    PAY,
    PRONOUNS,
    RESUME,
    YEARS,
    ask,
    change_path,
    close,
    headings,
    job,
    move_to_workday,
    named,
    names,
    path,
    save,
    seen_profile,
    want,
)
from tests.web.test_browser import MEASURE_CONTRAST
from tests.web.test_check_browser import OVERLAPPING_TARGETS, open_signed_in, tab_to
from tests.web.test_fields_browser import SIDEWAYS
from tests.web.test_jobs import PREFERENCES

__all__ = ["ai", "job", "mailing"]

ANSWER = field_name(PRONOUNS)


CONTRAST = f"""(item) => {{{MEASURE_CONTRAST}
  return contrast(ground(item), getComputedStyle(item).color);
}}"""


async def set_preparing(database: Database) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            update(ApplicationRecord).values(state="preparing", next_step_at=func.now())
        )


def headline(page: str) -> str:
    return page.split("</h1>", maxsplit=1)[0].rsplit(">", maxsplit=1)[-1]


def shown(page: str) -> dict[str, str]:
    return {
        name: item.attributes["value"] or ""
        for item in elements(page)
        if (name := item.attributes.get("name"))
        in ("seen", "thing", "asked_for", "only", "suggested", "profile_version")
    }


async def home(client: httpx2.AsyncClient) -> str:
    return (await client.get("/")).text


async def test_a_new_account_is_asked_for_its_details_and_nothing_else(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, _):
        page = await home(client)

    assert headline(page) == "Tell Applywell who you are"
    assert 'href="/setup/basics"' in page


async def test_what_is_missing_comes_one_after_the_other(app: RunningApp) -> None:
    await app.complete_setup()
    async with app.signed_in_client() as (client, _):
        page = await home(client)

    assert headline(page) == "Add your resume, then 1 more thing"
    first, after = page.split('id="home-after"')
    assert 'href="/profile/resume"' in first
    assert "Say which jobs you want" not in first
    assert "Say which jobs you want" in after


async def test_a_question_is_answered_on_the_first_page_and_the_next_one_follows(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS, PAY)
    async with app.signed_in_client() as (client, token):
        before = await home(client)
        saved = await save(client, token, f"{path(job)}?back=home", **{ANSWER: "they/them"})
        after = await home(client)
        told = (await client.get(saved.headers["location"])).text

    assert headline(before) == "One question for you, then 2 more things"
    assert f'action="{path(job)}?back=home"' in before
    assert "Gardener at Example Orchard" in before
    assert names(before) == {ANSWER, f"{ANSWER}-everywhere"}
    assert (saved.status_code, saved.headers["location"]) == (303, "/?said=saved")
    assert "Your answers are saved." in told
    assert field_name(PAY) in names(after)
    assert ANSWER not in names(after)
    view = await read_application(job.account_id, job.posting_id, database=database)
    assert [isinstance(one.outcome, Answered) for one in view.questions] == [True, False]


async def test_a_mistake_in_the_one_question_leaves_the_others_as_they_were(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PAY, PRONOUNS)
    async with app.signed_in_client() as (client, token):
        mistaken = await save(
            client, token, f"{path(job)}?back=home", only=PAY.id, **{field_name(PAY): "x" * 5_001}
        )

    [everywhere] = [
        one.attributes
        for one in elements(mistaken.text)
        if one.attributes.get("name") == f"{ANSWER}-everywhere"
    ]
    assert mistaken.status_code == 422
    assert "checked" in everywhere


async def test_a_question_asked_beside_another_profile_is_offered_anew(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS)
    async with app.signed_in_client() as (client, _):
        page = await home(client)
        seen = shown(page) | seen_profile(page)
        await state(Skill(name="Pruning"), database, job)
        news = await client.get("/overview/next", params=seen | {"typed": "true"})
        later = await client.get(
            "/overview/next", params=seen | {"typed": "true"} | shown(news.text)
        )
        untouched = await client.get("/overview/next", params=seen)

    assert untouched.headers["HX-Retarget"] == "#home-headline"
    assert shown(untouched.text)["profile_version"] != seen["profile_version"]
    assert "Your profile has changed" not in untouched.text
    assert news.headers["HX-Retarget"] == "#home-headline"
    assert "Your profile has changed since this was asked." in news.text
    assert later.status_code == 204


async def test_nothing_is_said_of_the_profile_where_no_question_is_shown(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    other = await want(app, database, "Baker")
    await ask(database, ai, job, EMAIL)
    async with app.signed_in_client() as (client, _):
        seen = shown(await home(client))
        await ask(database, ai, other, PRONOUNS)
        await close(database, other)
        await ask(database, ai, await want(app, database, "Cook"), EMAIL)
        news = await client.get("/overview/next", params=seen)

    assert news.status_code == 200
    assert "Your profile has changed" not in news.text


async def test_a_question_stays_while_its_application_is_prepared_again(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS)
    async with app.signed_in_client() as (client, token):
        page = await home(client)
        await set_preparing(database)
        await state(Skill(name="Pruning"), database, job)
        meanwhile = await client.get("/overview/next", params=shown(page) | seen_profile(page))
        entered = {ANSWER: "they/them", "only": PRONOUNS.id, "csrf_token": token}
        refused = await client.post(f"{path(job)}?back=home", data=entered | seen_profile(page))
        saved = await client.post(path(job), data=entered | seen_profile(refused.text))

    assert meanwhile.status_code == 204
    assert refused.status_code == 422
    assert 'value="they/them"' in refused.text
    assert saved.headers["location"] == f"{path(job)}?said=saved"


async def test_the_list_and_the_application_read_with_it_are_of_one_moment(
    database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS)

    async with database.consistent_reads() as session:
        [listed] = await list_wanted(session, job.account_id)
        await set_preparing(database)
        beside = await view_application(session, job)
    _, first = await list_with_one_read(job.account_id, lambda all_: all_[0], database=database)

    assert (listed.state, beside.wanted.state) == ("needs_you", "needs_you")
    assert first
    assert first.wanted.state == "preparing"


async def test_a_question_answered_in_another_tab_is_said_to_be_answered(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS, PAY)
    async with app.signed_in_client() as (client, token):
        await save(client, token, path(job), **{ANSWER: "they/them"})
        again = await save(
            client, token, f"{path(job)}?back=home", only=PRONOUNS.id, **{ANSWER: "she/her"}
        )
        told = (await client.get(again.headers["location"])).text

        of_nobody = again.headers["location"].replace(str(job.posting_id), str(uuid4()))
        unknown = (await client.get(of_nobody)).text

    assert "Nothing was saved, because “Pronouns” had already been answered." in told
    assert "open the application under Applications" in told
    assert "Nothing was saved, because the question had already been answered." in unknown


async def test_a_question_being_answered_stays_before_the_one_of_a_newer_application(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PAY, PRONOUNS)
    async with app.signed_in_client() as (client, token):
        await save(client, token, f"{path(job)}?back=home", only=PAY.id, **{field_name(PAY): "20"})
        await state(Skill(name="Pruning"), database, job)
        page = await home(client)
        await ask(database, ai, await want(app, database, "Baker"), PRONOUNS)
        news = await client.get("/overview/next", params=shown(page) | seen_profile(page))
        later = await client.get("/overview/next", params=shown(page) | shown(news.text))
        opened_anew = await home(client)

    assert news.headers["HX-Retarget"] == "#home-headline"
    assert headline(news.text) == "One question for you, then 3 more things"
    assert "Baker" in news.text
    assert later.status_code == 204
    assert "Baker at Example Orchard" in opened_anew


async def test_the_second_question_stays_when_the_first_is_asked_again(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PAY, PRONOUNS)
    async with app.signed_in_client() as (client, _):
        page = await home(client)
        second = shown(page) | {"only": PRONOUNS.id}
        moved = await client.get("/overview/next", params=second)
        settled = await client.get("/overview/next", params=second | shown(moved.text))

    assert names(moved.text) == {ANSWER, f"{ANSWER}-everywhere"}
    assert settled.status_code == 204


type LiveIn = Callable[[str], Awaitable[None]]


@pytest.fixture
def live_in(database: Database, job: WantedJob, use_model: UseModel) -> LiveIn:
    async def move(city: str) -> None:
        await state(Residence(city=city, country="GB"), database, job)
        use_model(drafted(text(city, LIVES)), reviewed(True))

    return move


async def test_another_suggestion_leaves_what_is_typed_over_the_first(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob, use_model: UseModel
) -> None:
    await state(Residence(city="Leeds", country="GB"), database, job)
    use_model(drafted(text("Leeds", LIVES)), reviewed(True))
    await ask(database, ai, job, NEAR)
    async with app.signed_in_client() as (client, token):
        page = await home(client)
        await state(Residence(city="York", country="GB"), database, job)
        use_model(drafted(text("York", LIVES)), reviewed(True))
        await prepare(database, ai, job)
        untouched = await client.get("/overview/next", params=shown(page))
        news = await client.get("/overview/next", params=shown(page) | {"typed": "true"})
        typed = {field_name(NEAR): "Leeds", "only": NEAR.id} | seen_profile(page)
        refused = await save(client, token, f"{path(job)}?back=home", **typed)
        opened_anew = await home(client)

    assert 'value="York"' in untouched.text
    assert "HX-Retarget" not in untouched.headers
    assert "The AI now suggests: <bdi>York</bdi>" in news.text
    assert refused.status_code == 422
    assert "The AI now suggests: <bdi>York</bdi>" in refused.text
    assert 'value="Leeds"' in page
    assert 'value="York"' in opened_anew
    assert news.headers["HX-Retarget"] == "#home-headline"
    assert "Your profile has changed since this was asked." in news.text


@pytest.mark.parametrize("required", [True, False])
async def test_a_suggestion_the_profile_no_longer_backs_is_not_offered(
    app: RunningApp, ai: Settings, job: WantedJob, live_in: LiveIn, *, required: bool
) -> None:
    database = app.context.database
    question = NEAR.model_copy(update={"required": required})
    await live_in("Leeds")
    await ask(database, ai, job, question)
    async with app.signed_in_client() as (client, token):
        await live_in("York")
        pages = [
            (await client.get(one)).text for one in (path(job), change_path(job, question), "/")
        ]
        name = field_name(question)
        offered = {one.attributes.get("value") or "" for page in pages for one in named(page, name)}
        untouched = await save(client, token, path(job), **{name: "", **seen_profile(pages[1])})
    [kept] = (await read_application(job.account_id, job.posting_id, database=database)).questions

    assert offered == {""}
    assert not any("Leeds" in page or "The AI suggests" in page for page in pages)
    assert "said=saved" not in untouched.headers.get("location", "")
    assert not isinstance(kept.outcome, Answered)


async def test_a_suggestion_on_the_open_first_page_goes_when_the_profile_changes(
    chromium: Browser, app: RunningApp, ai: Settings, job: WantedJob, live_in: LiveIn
) -> None:
    database = app.context.database
    await live_in("Leeds")
    await ask(database, ai, job, NEAR)
    page = await open_signed_in(chromium, app, "/")
    answer = page.locator(f"[name='{field_name(NEAR)}']")
    await expect(answer).to_have_value("Leeds")

    york = Residence(city="York", country="GB")
    await save_user_fact(job.account_id, york, database=database)

    await expect(answer).to_have_value("")
    await expect(page.get_by_text("Suggested by the AI.")).to_have_count(0)
    await page.close()


async def test_a_suggestion_the_person_replaced_is_not_told_as_a_new_one(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob, live_in: LiveIn
) -> None:
    await live_in("Leeds")
    await ask(database, ai, job, NEAR, YEARS)
    async with app.signed_in_client() as (client, token):
        page = (await client.get(path(job))).text
        seen = {"suggested": shown(page)["suggested"]} | seen_profile(page)
        typed = {field_name(NEAR): "Hull", field_name(YEARS): "soon"}
        refused = await save(client, token, path(job), **typed, **seen)

    assert refused.status_code == 422
    assert "The AI now suggests" not in refused.text


async def test_work_permission_that_was_skipped_is_named_until_it_is_said(
    app: RunningApp, database: Database, job: WantedJob
) -> None:
    async with app.signed_in_client() as (client, _):
        before = (await client.get("/overview/profile")).text
        said = WorkEligibility.for_market("india", authorized=True, needs_sponsorship=False)
        await save_user_fact(job.account_id, said, database=database)
        after = (await client.get("/overview/profile")).text

    assert "You skipped work permission for India" in before
    assert "You skipped work permission" not in after


async def test_the_news_about_the_profile_can_be_read_and_keeps_what_is_typed(
    chromium: Browser, app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS)
    page = await open_signed_in(chromium, app, "/")
    answer = page.get_by_role("textbox", name="Pronouns")
    await answer.fill("they/them")
    await save_user_fact(job.account_id, Skill(name="Pruning"), database=database)
    told = page.get_by_text("Your profile has changed since this was asked.")
    await expect(told).to_be_visible()
    for width in (390, 1440):
        await page.set_viewport_size({"width": width, "height": 800})
        for scheme in ("light", "dark"):
            await page.emulate_media(color_scheme=scheme)
            assert await told.evaluate(CONTRAST) >= 4.5, (width, scheme)
    await expect(answer).to_have_value("they/them")
    await page.close()


async def test_a_suggestion_nobody_touched_follows_the_profile_and_a_changed_one_stays(
    chromium: Browser, app: RunningApp, ai: Settings, job: WantedJob, live_in: LiveIn
) -> None:
    database = app.context.database

    await live_in("Leeds")
    await ask(database, ai, job, NEAR)
    page = await open_signed_in(chromium, app, "/")
    answer = page.locator(f"[name='{field_name(NEAR)}']")
    await expect(answer).to_have_value("Leeds")

    await live_in("York")
    await prepare(database, ai, job)
    await expect(answer).to_have_value("York")
    await expect(page.get_by_text("Suggested by the AI.")).to_be_visible()

    await answer.fill("Near Hull")
    await live_in("Bath")
    await prepare(database, ai, job)
    await expect(page.get_by_text("The AI now suggests: Bath")).to_be_visible()
    await expect(answer).to_have_value("Near Hull")
    await page.close()


async def test_what_is_typed_while_the_server_answers_is_kept(
    chromium: Browser, app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS)
    page = await open_signed_in(chromium, app, "/")
    answer = page.get_by_role("textbox", name="Pronouns")

    async def type_first(route: Route) -> None:
        response = await route.fetch()
        await answer.fill("they/them")
        await route.fulfill(response=response)

    await page.route("**/overview/next?*", type_first)
    await save_user_fact(job.account_id, Skill(name="Pruning"), database=database)
    await expect(page.get_by_text("Your profile has changed since this was asked.")).to_be_visible()
    await expect(answer).to_have_value("they/them")
    await page.unroute_all(behavior="wait")
    await page.close()


async def test_work_that_waits_for_a_paused_agent_is_not_said_to_go_on(
    chromium: Browser, app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, EMAIL)
    await upload(database, job.account_id)
    await save_job_preferences(job.account_id, PREFERENCES, database=database)
    page = await open_signed_in(chromium, app, "/")
    title = page.get_by_role("heading", level=1)
    await expect(title).to_have_text("Nothing needs you now")
    await expect(page.get_by_role("heading", name="Working on it now")).to_be_visible()

    await at_rest(page)
    await page.get_by_role("button", name="Pause").click()
    await expect(title).to_have_text("The agent is paused")
    await expect(page.get_by_role("heading", name="1 application waits for it")).to_be_visible()
    main_action = page.get_by_role("button", name="Resume the agent")
    await expect(main_action).to_be_visible()
    await expect(page.get_by_role("heading", name="Waiting until you resume")).to_be_visible()
    await expect(page.get_by_role("heading", name="Working on it now")).to_have_count(0)

    await after_the_quiet_moment(page)
    await main_action.click()
    await expect(title).to_have_text("Nothing needs you now")
    await page.close()


async def test_an_empty_answer_comes_back_to_the_first_page(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS)
    async with app.signed_in_client() as (client, token):
        empty = await save(client, token, f"{path(job)}?back=home", **{ANSWER: " "})
        elsewhere = await save(client, token, f"{path(job)}?back=//evil.example", **{ANSWER: "x"})

    assert empty.headers["location"] == "/?said=nothing"
    assert elsewhere.status_code == 422


async def test_a_question_only_the_profile_can_answer_leads_there(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, RESUME)
    async with app.signed_in_client() as (client, _):
        page = await home(client)

    assert 'id="next-form"' not in page
    assert "This application needs your resume" in page
    assert 'href="/profile/resume"' in page


async def test_an_application_to_approve_and_then_an_email_are_led_to(
    app: RunningApp, database: Database, ai: Settings, mailing: Mailing
) -> None:
    await mailing.write()
    ready = await want(app, database, "Baker")
    await ask(database, ai, ready, EMAIL)
    async with app.signed_in_client() as (client, _):
        approving = await home(client)
        await close(database, ready)
        reading = await home(client)

    assert headline(approving) == "One application to approve, then 2 more things"
    assert f'href="{path(ready)}"' in approving
    assert headline(reading) == "One email to read, then 1 more thing"
    assert f'href="{path(mailing.job)}/email"' in reading


async def test_what_comes_next_is_named_with_what_it_needs_and_the_rest_is_counted(
    app: RunningApp, database: Database, ai: Settings
) -> None:
    await app.complete_setup()
    for title in ("Baker", "Cook"):
        await ask(database, ai, await want(app, database, title), EMAIL)
    await ask(database, ai, await want(app, database, "Florist"), PRONOUNS)
    async with app.signed_in_client() as (client, _):
        page = await home(client)

    first, after = page.split('id="home-after"')
    assert headline(page) == "One question for you, then 4 more things"
    assert "Florist" in first
    assert "Florist" not in after
    assert after.count("To approve") == 2
    assert "Add your resume" in after
    assert "Say which jobs you want" in after
    assert "See all in Applications" not in after


async def test_only_applications_are_counted_without_their_names(
    app: RunningApp, database: Database, ai: Settings
) -> None:
    await app.complete_setup()
    for title in ("Baker", "Cook", "Florist", "Gardener", "Tailor"):
        await ask(database, ai, await want(app, database, title), EMAIL)
    async with app.signed_in_client() as (client, _):
        page = await home(client)

    after = page.split('id="home-after"')[1]
    assert headline(page) == "One application to approve, then 6 more things"
    assert after.count("To approve") == 3
    assert "See all in Applications" in after
    assert "Add your resume" in after
    assert "Say which jobs you want" in after


async def test_what_was_done_in_another_tab_is_no_longer_asked_for(
    chromium: Browser, app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS)
    page = await open_signed_in(chromium, app, "/")
    title = page.get_by_role("heading", level=1)
    await expect(title).to_have_text("One question for you, then 2 more things")

    await decide_on_job(job.account_id, job.posting_id, "skip", database=database)
    await expect(title).to_have_text("Add your resume, then 1 more thing")
    await upload(database, job.account_id)
    await expect(title).to_have_text("Say which jobs you want")
    await page.close()


async def test_a_job_only_the_person_can_apply_for_is_led_to(
    app: RunningApp, database: Database, job: WantedJob
) -> None:
    await move_to_workday(database, job)
    async with app.signed_in_client() as (client, _):
        page = await home(client)

    assert headline(page).startswith("One job to apply for yourself")
    assert f'href="{path(job)}"' in page


async def test_the_part_is_left_alone_while_its_question_stands(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS)
    other = await want(app, database, "Baker")
    async with app.signed_in_client() as (client, _):
        seen = shown(await home(client))
        same = await client.get("/overview/next", params=seen)
        await close(database, other)
        await ask(database, ai, await want(app, database, "Cook"), EMAIL)
        counted = await client.get("/overview/next", params=seen)
        await close(database, job)
        gone = await client.get("/overview/next", params=shown(counted.text))

    assert same.status_code == 204
    assert counted.headers["HX-Retarget"] == "#home-headline"
    assert headline(counted.text) == "One question for you, then 3 more things"
    assert "next-form" not in counted.text
    assert "HX-Retarget" not in gone.headers
    assert headline(gone.text) == "One application to approve, then 2 more things"


async def test_the_first_page_says_what_is_worked_on_and_what_was_sent(
    app: RunningApp, database: Database, job: WantedJob
) -> None:
    sent = await want(app, database, "Baker")
    assert await record_applied_by_hand(sent, database=database)
    async with app.signed_in_client() as (client, _):
        page = (await client.get("/overview/activity")).text

    assert headings(page) == ["Working on it now", "Sent for you"]
    assert "Gardener at Example Orchard" in page
    assert "Step 2 of 4: Getting the answers ready" in page
    assert "Baker" in page
    assert "<html" not in page


async def test_a_question_is_answered_by_keyboard_and_news_keeps_what_is_typed(
    chromium: Browser, app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS, PAY)
    page = await open_signed_in(chromium, app, "/")
    await tab_to(page, page.get_by_role("textbox", name="Pronouns"))
    await page.keyboard.type("they/them")

    await ask(database, ai, await want(app, database, "Baker"), EMAIL)

    await expect(page.get_by_role("heading", level=1)).to_have_text(
        "One question for you, then 3 more things"
    )
    await expect(page.get_by_role("textbox", name="Pronouns")).to_have_value("they/them")
    await tab_to(page, page.get_by_role("button", name="Save and go on"))
    await page.keyboard.press("Enter")
    await expect(page.get_by_role("textbox", name=PAY.label)).to_be_visible()
    await expect(page.get_by_text("Your answers are saved.")).to_be_visible()
    await page.close()


async def test_the_menu_stays_in_reach_on_a_phone_and_covers_nothing(
    chromium: Browser, app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS)
    page = await open_signed_in(chromium, app, "/")
    for width, zoomed in ((320, False), (320, True), (768, False), (1440, False)):
        await page.set_viewport_size({"width": width, "height": 640})
        await page.evaluate("scrollTo(0, 0)")
        await page.evaluate(
            "size => document.documentElement.style.fontSize = size", "200%" if zoomed else ""
        )
        assert await page.evaluate(SIDEWAYS) == 0, (width, zoomed)
        for name in ("Home", "Jobs", "Applications", "Profile", "Settings"):
            await expect(page.get_by_role("link", name=name, exact=True)).to_be_in_viewport()
        assert await page.evaluate("""() => {
          scrollTo(0, document.documentElement.scrollHeight);
          const bar = document.querySelector(".nav").getBoundingClientRect();
          const last = document.querySelector(".home").getBoundingClientRect();
          return bar.left > 0 || last.left >= bar.right || last.bottom <= bar.top;
        }"""), (width, zoomed)
    await page.close()


async def test_what_can_be_pressed_after_the_question_has_a_place_of_its_own(
    chromium: Browser, app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS)
    for number in range(5):
        await ask(database, ai, await want(app, database, f"Baker {number}"), PRONOUNS)
    page = await open_signed_in(chromium, app, "/")
    await expect(page.get_by_role("link", name="See all in Applications")).to_be_visible()
    for width in (320, 768, 1440):
        await page.set_viewport_size({"width": width, "height": 640})
        for text_size in ("100%", "150%", "200%"):
            await page.evaluate("size => document.documentElement.style.fontSize = size", text_size)
            assert await page.evaluate(OVERLAPPING_TARGETS) == [], (text_size, width)


async def test_a_long_suggestion_does_not_push_the_question_away(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob, live_in: LiveIn
) -> None:
    await live_in("Leeds")
    await ask(database, ai, job, NEAR)
    async with app.signed_in_client() as (client, _):
        page = await home(client)
        await live_in("Llanfair" * 11)
        await prepare(database, ai, job)
        news = await client.get("/overview/next", params=shown(page) | {"typed": "true"})

    assert "The AI now suggests something else" in news.text
    assert "Llanfair" not in news.text


async def test_what_a_suggestion_is_based_on_stays_open_and_follows_the_profile(
    chromium: Browser, app: RunningApp, ai: Settings, job: WantedJob, live_in: LiveIn
) -> None:
    database = app.context.database
    await live_in("Leeds")
    await ask(database, ai, job, NEAR)
    page = await open_signed_in(chromium, app, "/")
    summary = page.locator("#home-next summary")
    version = page.locator("#next-profile")
    await summary.click()
    before = await version.input_value()
    await save_user_fact(job.account_id, Skill(name="Pruning"), database=database)

    await expect(version).not_to_have_value(before)
    await expect(summary).to_be_focused()
    await expect(page.locator("#home-next details")).to_have_attribute("open", "")
    await expect(page.locator("#home-next details li")).to_be_visible()
    await page.close()


async def test_the_focus_stays_where_it_was_when_the_question_is_shown_anew(
    chromium: Browser, app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS)
    page = await open_signed_in(chromium, app, "/")
    for name, role in (("Save and go on", "button"), ("See the whole application", "link")):
        focused = page.locator("#home-next").get_by_text(name)
        press = page.locator("#next-save" if role == "button" else "#next-whole")
        await expect(focused).to_be_visible()
        await press.focus()
        async with page.expect_response("**/overview/next?*"):
            await save_user_fact(job.account_id, Skill(name=name), database=database)
        await expect(press).to_be_focused()
    await page.close()
