import re
from collections.abc import AsyncGenerator, Callable

import httpx2
import pytest
from playwright.async_api import Browser, expect
from pydantic import SecretStr

from applywell.config import Settings
from applywell.db import resumes
from applywell.db.connection import Database
from applywell.schemas.resumes import ResumeProblem
from applywell.schemas.scans import ScanReading
from applywell.schemas.stored_resumes import ResumeState, ResumeSummary
from applywell.services.career_facts import read_career_facts
from applywell.services.scan_permissions import find_scan_reading
from applywell.web.check_wording import FROM_PICTURES, TYPE_THE_WORD, UNREADABLE
from applywell.web.resume_wording import NOT_READ_OTHER_RECIPIENT
from tests.db.test_resume_facts import read
from tests.services.checked_resumes import checked, skill
from tests.web.conftest import RunningApp, running_app
from tests.web.resume_uploads import PATH, WORD, account_of, send_file, stored
from tests.web.test_check_browser import SMALL_TARGETS, open_signed_in
from tests.web.test_fields_browser import SIDEWAYS
from tests.web.test_resume_browser import press
from tests.web.test_resume_live import claim, fetch
from tests.web.test_resume_upload import shown

FORM = 'id="resume-read-scan-form"'
READ_SCAN = f"{PATH}/read-scan"
SETTINGS = "/settings"
CHECK = "/profile/check"
FIELDS = re.compile(r'name="(resume_id|uploaded_at|recipient)" value="([^"]+)"')


@pytest.fixture
async def seeing(
    app_settings: Callable[..., Settings], database: Database
) -> AsyncGenerator[RunningApp]:
    """An installation with a model that sees pictures."""
    configured = app_settings(
        llm_model="ollama:reads",
        llm_vision_model="groq:sees-pictures",
        llm_vision_api_key=SecretStr("a-key"),
    )
    async with running_app(configured) as running:
        yield running


async def fail_as_scan(app: RunningApp) -> None:
    held = await claim(app)
    async with app.context.database.unit_of_work() as session:
        await resumes.fail_resume_reading(session, held, ResumeProblem.NO_TEXT)


async def unread_scan(client: httpx2.AsyncClient, app: RunningApp, token: str) -> ResumeSummary:
    await send_file(client, token)
    await fail_as_scan(app)
    kept = await stored(app)
    assert kept is not None
    return kept


async def permission(app: RunningApp) -> ScanReading:
    context = app.context
    found = await find_scan_reading(
        await account_of(app), database=context.database, settings=context.settings
    )
    assert found is not None
    return found


def fields(page: str) -> dict[str, str]:
    form = page[page.index(FORM) :]
    return dict(FIELDS.findall(form[: form.index("</form>")]))


async def ask(client: httpx2.AsyncClient, token: str, asked: dict[str, str]) -> httpx2.Response:
    return await client.post(READ_SCAN, data={"csrf_token": token, **asked})


async def test_a_scan_is_offered_to_be_read_only_with_who_receives_it(seeing: RunningApp) -> None:
    async with seeing.signed_in_client() as (client, token):
        await unread_scan(client, seeing, token)
        page = (await client.get(PATH)).text
        update = await fetch(client, shown=True)

    for text in (page, update.text):
        assert fields(text)["recipient"] == "Groq"
        assert "The pictures go to Groq" in shown(text)
        assert "Allow this and read it" in text
    assert not (await permission(seeing)).allowed


async def test_nothing_is_offered_where_no_model_sees_pictures(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        await unread_scan(client, app, token)
        page = (await client.get(PATH)).text
        settings = (await client.get(f"{SETTINGS}/scans")).text

    assert FORM not in page
    assert "Scanned resumes" not in settings


async def test_a_word_file_without_text_is_not_offered(seeing: RunningApp) -> None:
    async with seeing.signed_in_client() as (client, token):
        await send_file(client, token, WORD, "resume.docx")
        await fail_as_scan(seeing)
        page = (await client.get(PATH)).text

    assert FORM not in page


async def test_the_yes_is_kept_and_the_scan_waits_to_be_read(seeing: RunningApp) -> None:
    async with seeing.signed_in_client() as (client, token):
        await unread_scan(client, seeing, token)
        asked = fields((await client.get(PATH)).text)
        first = await ask(client, token, asked)
        queued = await stored(seeing)
        second = await ask(client, token, asked)

    assert (first.status_code, first.headers["location"]) == (303, PATH)
    assert second.status_code == 303
    assert queued is not None
    assert queued.state is ResumeState.WAITING
    assert await stored(seeing) == queued
    assert (await permission(seeing)).allowed


async def test_a_scan_sent_before_the_yes_can_be_read_after_it(seeing: RunningApp) -> None:
    async with seeing.signed_in_client() as (client, token):
        await unread_scan(client, seeing, token)
        await client.post(f"{SETTINGS}/scans", data={"csrf_token": token, "recipient": "Groq"})
        page = (await client.get(PATH)).text

    assert "Read it from pictures" in page
    assert "You allowed this." in page


async def test_a_page_that_names_another_recipient_sends_nothing(seeing: RunningApp) -> None:
    async with seeing.signed_in_client() as (client, token):
        kept = await unread_scan(client, seeing, token)
        asked = fields((await client.get(PATH)).text) | {"recipient": "Somebody else"}
        refused = await ask(client, token, asked)
        page = shown((await client.get(refused.headers["location"])).text)

    assert NOT_READ_OTHER_RECIPIENT in page
    assert await stored(seeing) == kept
    assert not (await permission(seeing)).allowed


async def test_asking_needs_the_token_and_counts_with_the_uploads(
    app_settings: Callable[..., Settings], seeing: RunningApp
) -> None:
    limited = seeing.context.settings.model_copy(update={"resume_upload_max_attempts": 1})
    async with running_app(limited) as app, app.signed_in_client() as (client, token):
        kept = await unread_scan(client, app, token)
        asked = fields((await client.get(PATH)).text)
        forged = await ask(client, "wrong", asked)
        over = await ask(client, token, asked)

        assert await stored(app) == kept

    assert (forged.status_code, over.status_code) == (403, 429)


async def test_the_yes_is_given_and_taken_back_in_settings(seeing: RunningApp) -> None:
    async with seeing.signed_in_client() as (client, token):
        before = (await client.get(f"{SETTINGS}/scans")).text
        wrong = await client.post(
            f"{SETTINGS}/scans", data={"csrf_token": token, "recipient": "Somebody else"}
        )
        still = await permission(seeing)
        given = await client.post(
            f"{SETTINGS}/scans", data={"csrf_token": token, "recipient": "Groq"}
        )
        allowed = await permission(seeing)
        during = (await client.get(given.headers["location"])).text
        taken = await client.post(f"{SETTINGS}/scans/off", data={"csrf_token": token})
        after = (await client.get(taken.headers["location"])).text
        by_link = await client.get(f"{SETTINGS}/scans/off")

    assert "Allow pictures" in before
    assert (wrong.headers["location"], still.allowed) == (
        "/settings/scans?done=scans-unchanged",
        False,
    )
    assert allowed.allowed
    assert "Stop sending pictures" in during
    assert "Allow pictures" in after
    assert not (await permission(seeing)).allowed
    assert by_link.headers["location"] == f"{SETTINGS}/scans"


async def test_a_copied_resume_asks_to_be_compared_while_something_waits(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    account_id = await account_of(app)
    resume = checked(skills=(skill("Pruning"),)).model_copy(update={"from_pictures": True})
    await read(database, account_id, resume)
    [target] = (await read_career_facts(account_id, database=database)).skills
    async with app.signed_in_client() as (client, token):
        waiting = shown((await client.get(CHECK)).text)
        await client.post(f"{CHECK}/{target.id}/confirm", data={"csrf_token": token})
        done = shown((await client.get(CHECK)).text)

    assert FROM_PICTURES in waiting
    assert FROM_PICTURES not in done


@pytest.mark.parametrize("htmx", [True, False])
async def test_a_missing_word_has_to_be_typed_before_it_is_kept(
    app: RunningApp, database: Database, htmx: bool
) -> None:
    await app.complete_setup()
    account_id = await account_of(app)
    await read(database, account_id, checked(skills=(skill("Tree [?]"),)))
    [target] = (await read_career_facts(account_id, database=database)).skills
    path = f"{CHECK}/{target.id}"
    async with app.signed_in_client() as (client, token):
        page = (await client.get(CHECK)).text
        refused = await client.post(
            f"{path}/confirm",
            data={"csrf_token": token},
            headers={"HX-Request": "true"} if htmx else {},
            follow_redirects=True,
        )
        form = {"csrf_token": token, "kind": "skill"}
        unfinished = await client.post(f"{path}/correct", data=form | {"name": "Tree [?] care"})
        [still] = (await read_career_facts(account_id, database=database)).skills
        saved = await client.post(f"{path}/correct", data=form | {"name": "Tree care"})

    assert UNREADABLE in shown(page)
    assert f"{path}/confirm" not in page
    assert UNREADABLE in shown(refused.text)
    assert unfinished.status_code == 422
    assert TYPE_THE_WORD in shown(unfinished.text)
    assert still.confirmed_at is None
    assert saved.status_code == 303
    [kept] = (await read_career_facts(account_id, database=database)).skills
    assert kept.confirmed_at is not None


async def test_a_person_allows_a_scan_with_the_keyboard_at_every_width(
    chromium: Browser, seeing: RunningApp
) -> None:
    async with seeing.signed_in_client() as (client, token):
        await unread_scan(client, seeing, token)
    page = await open_signed_in(chromium, seeing, PATH)
    for path, text_size in (
        (PATH, "100%"),
        (f"{SETTINGS}/scans", "100%"),
        (f"{SETTINGS}/scans", "200%"),
    ):
        await page.goto(f"{seeing.url}{path}")
        await page.evaluate("size => document.documentElement.style.fontSize = size", text_size)
        for width in (320, 768, 1440):
            await page.set_viewport_size({"width": width, "height": 900})
            assert await page.evaluate(SIDEWAYS) == 0, (path, text_size, width)
            assert await page.evaluate(SMALL_TARGETS) == [], (path, text_size, width)
    await page.goto(f"{seeing.url}{PATH}")
    button = page.get_by_role("button", name="Allow this and read it")
    await expect(button).to_have_accessible_description(re.compile("The pictures go to Groq"))
    await button.focus()
    await page.keyboard.press("Enter")
    await expect(page.locator("#stored-resume-details")).to_contain_text("Waiting to be read")
    await expect(button).to_have_count(0)

    await fail_as_scan(seeing)
    await expect(page.get_by_role("button", name="Read it from pictures")).to_be_visible()

    await page.goto(f"{seeing.url}{SETTINGS}/scans")
    await press(page, "Stop sending pictures")
    await expect(page.get_by_role("button", name="Allow pictures")).to_be_visible()
    assert not (await permission(seeing)).allowed
    await page.close()
