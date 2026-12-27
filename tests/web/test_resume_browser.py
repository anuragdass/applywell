from collections.abc import Callable
from uuid import UUID

import pytest
from playwright.async_api import (
    FilePayload,
    Locator,
    Page,
    ViewportSize,
    async_playwright,
    expect,
)
from sqlalchemy import delete

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.models import AccountSessionRecord
from applywell.schemas.resumes import MEBIBYTE
from applywell.web.file_rules import RESUME_FILE
from applywell.web.middleware.body_limit import UploadRefusal, UploadRefusedError
from applywell.web.resume_wording import NO_FILE, refusal_sentence
from tests.web.conftest import RunningApp, after_the_quiet_moment, running_app
from tests.web.test_browser import fill_access_form, fill_basics
from tests.web.test_fields_browser import SIDEWAYS
from tests.web.test_upload_browser import UploadSpeed

PHONE_SCREEN = ViewportSize(width=320, height=640)
PDF: FilePayload = {
    "name": "Asha_Testwell_resume_for_every_application_final_version_2.pdf",
    "mimeType": "application/pdf",
    "buffer": b"%PDF-1.7 invented",
}
WORD: FilePayload = {
    "name": "Asha resume.docx",
    "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "buffer": b"PK\x03\x04 invented",
}
TOO_LARGE: FilePayload = {
    "name": "Huge.pdf",
    "mimeType": "application/pdf",
    "buffer": b"%PDF" + bytes(RESUME_FILE.max_bytes + MEBIBYTE),
}
TEXT_AS_PDF: FilePayload = {
    "name": "Notes.pdf",
    "mimeType": "application/pdf",
    "buffer": b"words",
}


def shown_file(page: Page, name: str) -> Locator:
    return page.locator("#stored-resume-details").get_by_text(name, exact=True)


async def choose(page: Page, file: FilePayload) -> None:
    await page.locator("#resume").set_input_files(file)


async def press(page: Page, button: str) -> None:
    await page.get_by_role("button", name=button, exact=True).click()


async def assert_fits(page: Page) -> None:
    assert await page.evaluate(SIDEWAYS) == 0


async def fill_basics_by_hand(page: Page) -> None:
    await page.get_by_label("Full name").fill("Asha Testwell")
    await page.get_by_label("Country you live in").select_option("IN")
    await page.get_by_label("Country code").select_option("IN")
    await page.get_by_label("City you live in").fill("Pune")
    await page.get_by_label("Phone number").fill("98765 43210")
    await page.get_by_label("India", exact=True).check()


@pytest.mark.parametrize("scripts", [True, False])
async def test_a_person_sends_replaces_removes_and_skips_a_resume(
    app: RunningApp, scripts: bool
) -> None:
    resume_url = f"{app.url}/setup/resume"
    work_url = f"{app.url}/setup/work-eligibility"
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page(viewport=PHONE_SCREEN, java_script_enabled=scripts)
        page.set_default_timeout(10_000)
        await page.goto(f"{app.url}/signup")
        await fill_access_form(page)
        await press(page, "Create account")
        if scripts:
            await fill_basics(page)
        else:
            await fill_basics_by_hand(page)
        await press(page, "Save and continue")

        await expect(page).to_have_url(resume_url)
        await assert_fits(page)
        await press(page, "Send and continue")
        await expect(page.locator("#resume-error")).to_contain_text(NO_FILE)
        await after_the_quiet_moment(page)
        await choose(page, TEXT_AS_PDF)
        await press(page, "Send and continue")
        await expect(page.locator("#resume-error")).to_contain_text(RESUME_FILE.wrong_kind)
        await expect(page.locator("#resume-error")).to_contain_text("“Notes.pdf” was not kept")
        await assert_fits(page)

        await choose(page, PDF)
        await after_the_quiet_moment(page)
        await press(page, "Send and continue")
        await expect(page).to_have_url(work_url)

        await page.goto(resume_url)
        await expect(shown_file(page, PDF["name"])).to_be_visible()
        await expect(page.get_by_text("Waiting to be read.")).to_be_visible()
        await assert_fits(page)
        await choose(page, WORD)
        await press(page, "Send new resume")
        await expect(page).to_have_url(work_url)

        await page.goto(resume_url)
        await expect(shown_file(page, WORD["name"])).to_be_visible()
        remove = page.get_by_role("button", name="Yes, remove it")
        await expect(remove).to_be_hidden()
        await page.get_by_text("Remove this resume").click()
        await assert_fits(page)
        await remove.click()
        await expect(page.get_by_text(WORD["name"])).to_have_count(0)
        await after_the_quiet_moment(page)

        await press(page, "Skip for now")
        await expect(page).to_have_url(work_url)
        await page.goto(f"{app.url}/")
        await page.get_by_role("link", name="Add your resume").click()
        await expect(page).to_have_url(f"{app.url}/profile/resume")
        await chromium.close()


@pytest.mark.parametrize("scripts", [True, False])
async def test_a_file_that_is_too_large_is_explained_on_the_page(
    app: RunningApp, scripts: bool
) -> None:
    await app.complete_basics()
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page(java_script_enabled=scripts)
        page.set_default_timeout(10_000)
        await page.goto(f"{app.url}/login")
        await fill_access_form(page)
        await press(page, "Sign in")
        await expect(page).to_have_url(f"{app.url}/setup/resume")

        await choose(page, TOO_LARGE)
        if not scripts:
            await press(page, "Send and continue")

        await expect(page.locator("#resume-error")).to_contain_text(RESUME_FILE.too_large)
        await expect(page.get_by_role("button", name="Send and continue")).to_be_visible()
        await chromium.close()


async def test_a_session_that_ended_leads_to_sign_in_from_the_control(app: RunningApp) -> None:
    await app.complete_basics()
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page()
        page.set_default_timeout(10_000)
        await page.goto(f"{app.url}/login")
        await fill_access_form(page)
        # The page looks for news once it is connected, and that too notices an ended session.
        async with page.expect_response(lambda response: "/stored" in response.url):
            await press(page, "Sign in")
        await choose(page, PDF)
        async with app.context.database.unit_of_work() as session:
            await session.execute(delete(AccountSessionRecord))

        await press(page, "Send and continue")

        await expect(page).to_have_url(f"{app.url}/login?expired=1")
        await chromium.close()


# Chrome sends a request again, unasked, after some answers on a connection it has used before.
@pytest.mark.parametrize("scripts", [True, False])
async def test_a_file_that_arrives_too_slowly_is_sent_once_and_explained(
    app_settings: Callable[..., Settings],
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    scripts: bool,
) -> None:
    taken_in: list[UUID] = []
    async with running_app(app_settings(resume_upload_receive_seconds=1)) as app:
        await app.complete_basics()
        count = app.context.attempt_limits.count_resume_reading

        async def count_and_record(account_id: UUID) -> None:
            taken_in.append(account_id)
            await count(account_id)

        monkeypatch.setattr(app.context.attempt_limits, "count_resume_reading", count_and_record)
        async with async_playwright() as playwright:
            chromium = await playwright.chromium.launch()
            page = await chromium.new_page(java_script_enabled=scripts)
            page.set_default_timeout(20_000)
            await page.goto(f"{app.url}/login")
            await fill_access_form(page)
            await press(page, "Sign in")
            await expect(page).to_have_url(f"{app.url}/setup/resume")
            speed = await UploadSpeed.of(page)
            await speed.limit(400_000)
            await choose(page, {**PDF, "buffer": b"%PDF-" + bytes(MEBIBYTE)})

            await press(page, "Send and continue")

            sentence = refusal_sentence(UploadRefusedError(UploadRefusal.TOO_SLOW))
            await expect(page.locator("#resume-error")).to_contain_text(sentence, timeout=20_000)
            await page.wait_for_timeout(1000)
            await chromium.close()

    assert len(taken_in) == 1
