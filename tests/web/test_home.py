import httpx2
from playwright.async_api import Browser, expect

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.schemas.application_answers import Answered
from applywell.schemas.applications import WantedJob
from applywell.schemas.career import Skill
from applywell.services.applications import read_application, record_applied_by_hand
from applywell.services.job_decisions import decide_on_job
from applywell.web.application_form import field_name
from tests.db.test_resume_facts import upload
from tests.graphs.test_application import EMAIL, ai, state
from tests.services.emailing import Mailing, mailing
from tests.web.conftest import RunningApp
from tests.web.markup import elements
from tests.web.test_applications import (
    PAY,
    PRONOUNS,
    RESUME,
    ask,
    close,
    headings,
    job,
    move_to_workday,
    names,
    path,
    save,
    seen_profile,
    want,
)
from tests.web.test_check_browser import OVERLAPPING_TARGETS, open_signed_in, tab_to
from tests.web.test_fields_browser import SIDEWAYS

__all__ = ["ai", "job", "mailing"]

ANSWER = field_name(PRONOUNS)


def headline(page: str) -> str:
    return page.split("</h1>", maxsplit=1)[0].rsplit(">", maxsplit=1)[-1]


def shown(page: str) -> dict[str, str]:
    return {
        name: item.attributes["value"] or ""
        for item in elements(page)
        if (name := item.attributes.get("name")) in ("seen", "thing")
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
        news = await client.get("/overview/next", params=seen)
        later = await client.get("/overview/next", params=seen | shown(news.text))

    assert news.headers["HX-Retarget"] == "#home-headline"
    assert "Your profile has changed since this was asked." in news.text
    assert later.status_code == 204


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
