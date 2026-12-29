from uuid import uuid4

import pytest
from playwright.async_api import Browser, expect

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.schemas.applications import WantedJob
from applywell.services.applications import record_applied_by_hand
from tests.graphs.test_application import ai, state
from tests.services.requirement_fit.asking import Asks, was_read
from tests.services.resume_facts.fake_model import UseModel
from tests.services.test_interview_questions import questions
from tests.services.test_interviews import QUESTION, Preparing
from tests.services.test_resume_choice import SMALL, WORK
from tests.web.conftest import RunningApp
from tests.web.test_applications import job, path, save
from tests.web.test_applications_browser import SMALL_TARGETS
from tests.web.test_check_browser import open_signed_in, tab_to
from tests.web.test_fields_browser import SIDEWAYS

__all__ = ["ai", "job"]

OTHER_QUESTION = "How would you keep deer away?"
# As the model sees the facts: 1 the job, 2 the plan, 3 the trees.
ANSWER = questions((1, QUESTION, (3,)), (2, OTHER_QUESTION, ()))


@pytest.fixture
async def preparing(database: Database, ai: Settings, job: WantedJob) -> Preparing:
    await was_read(
        database,
        job.posting_id,
        Asks("skill", ("orchards",), says="You know orchards."),
        Asks("skill", ("fences",), says="You build fences."),
    )
    await state(WORK, database, job)
    assert await record_applied_by_hand(job, database=database)
    return Preparing(database, ai, job)


def interview_path(job: WantedJob) -> str:
    return f"{path(job)}/interview"


async def test_questions_are_asked_for_and_shown_with_what_answers_them(
    app: RunningApp, preparing: Preparing, use_model: UseModel
) -> None:
    where = interview_path(preparing.job)
    async with app.signed_in_client() as (client, token):
        application = (await client.get(path(preparing.job))).text
        before = (await client.get(where)).text
        asked = await save(client, token, where)
        waiting = (await client.get(asked.headers["location"])).text
        use_model(ANSWER)
        await preparing.prepare(await preparing.claim())
        ready = (await client.get(f"{where}/questions")).text

    assert f'href="{where}"' in application
    assert "Write my questions" in before
    assert "Your questions are being written" in waiting
    assert "Write my questions" not in waiting
    assert QUESTION in ready
    assert "You know orchards." in ready
    assert SMALL in ready
    assert "Nothing in your profile answers this." in ready


async def test_questions_that_could_not_be_written_can_be_asked_for_again(
    app: RunningApp, preparing: Preparing, use_model: UseModel
) -> None:
    use_model(questions())
    await preparing.ask()
    await preparing.prepare(await preparing.claim())
    async with app.signed_in_client() as (client, _):
        page = (await client.get(interview_path(preparing.job))).text

    assert "No questions could be written for this job." in page
    assert "Try again" in page


async def test_before_applying_there_is_no_interview_to_prepare(
    app: RunningApp, database: Database, job: WantedJob
) -> None:
    await was_read(database, job.posting_id, Asks("skill", ("orchards",)))
    async with app.signed_in_client() as (client, token):
        application = (await client.get(path(job))).text
        page = await client.get(interview_path(job))
        part = await client.get(f"{interview_path(job)}/questions", headers={"HX-Request": "true"})
        asked = await save(client, token, interview_path(job))
        unknown = await client.get(f"/applications/{uuid4()}/interview")
        forged = await client.post(interview_path(job))

    assert "Prepare for an interview" not in application
    assert (page.status_code, page.headers["location"]) == (303, path(job))
    assert (part.status_code, part.headers["HX-Redirect"]) == (204, path(job))
    assert asked.status_code == 303
    assert unknown.status_code == 404
    assert forged.status_code == 403


async def test_the_questions_arrive_on_the_open_page(
    chromium: Browser, app: RunningApp, preparing: Preparing, use_model: UseModel
) -> None:
    page = await open_signed_in(chromium, app, path(preparing.job))
    await tab_to(page, page.get_by_role("link", name="Prepare for an interview"))
    await page.keyboard.press("Enter")
    await tab_to(page, page.get_by_role("button", name="Write my questions"))
    await page.keyboard.press("Enter")
    await expect(page.get_by_text("Your questions are being written")).to_be_visible()

    use_model(ANSWER)
    await preparing.prepare(await preparing.claim())

    await expect(page.get_by_role("heading", name=QUESTION)).to_be_visible()
    for width in (320, 768, 1440):
        await page.set_viewport_size({"width": width, "height": 800})
        for size in ("100%", "200%"):
            await page.evaluate("size => document.documentElement.style.fontSize = size", size)
            assert await page.evaluate(SIDEWAYS) == 0, (width, size)
            assert await page.evaluate(SMALL_TARGETS) == [], (width, size)
    await page.close()
