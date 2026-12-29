from uuid import UUID, uuid4

import httpx2
import pytest
from playwright.async_api import Browser, expect

from applywell.config import Settings
from applywell.db.applications import prepare_anew
from applywell.db.connection import Database
from applywell.db.submissions import begin_sending, load_submission
from applywell.schemas.applications import WantedJob
from applywell.schemas.profile import FullName, WorkEligibility
from applywell.schemas.submissions import SentAnswers, SubmissionClaim
from applywell.services.resume_text import read_resume
from applywell.web.application_form import field_name
from tests.db.test_resumes import keep
from tests.db.test_submissions import approve_as_shown, claim
from tests.graphs.test_application import EMAIL, ai, ask_in_form, prepare, state
from tests.services.requirement_fit.asking import Asks, was_read
from tests.services.resume_facts.fake_model import UseModel
from tests.services.test_resume_choice import (
    BETTER_LARGE,
    BETTER_SMALL,
    BOTH_TRUE,
    LARGE,
    RESUME,
    REWORDED,
    SMALL,
    WORK,
    Fitting,
)
from tests.web.conftest import RunningApp
from tests.web.markup import elements
from tests.web.test_applications import PRONOUNS, ask, headings, job, path, save
from tests.web.test_applications_browser import SMALL_TARGETS
from tests.web.test_check_browser import open_signed_in, tab_to
from tests.web.test_fields_browser import SIDEWAYS
from tests.web.test_sending import seen

__all__ = ["ai", "job"]

HEADING = "Resume for this job"


@pytest.fixture
async def fitting(database: Database, ai: Settings, use_model: UseModel, job: WantedJob) -> Fitting:
    use_model()
    await keep(database, job.account_id)
    await was_read(database, job.posting_id, Asks("skill", ("Orchards",)))
    for value in (FullName(name="Asha Testperson"), WORK):
        await state(value, database, job)
    await ask(database, ai, job, EMAIL, RESUME)
    return Fitting(database, ai, job, use_model)


async def make(fitting: Fitting) -> None:
    assert await fitting.ask()
    await fitting.make(REWORDED, BOTH_TRUE)


def choice_path(fitting: Fitting) -> str:
    return f"{path(fitting.job)}/resume"


def ticked(page: str) -> list[str]:
    return [
        item.attributes["value"] or ""
        for item in elements(page)
        if item.attributes.get("name") == "reworded" and "checked" in item.attributes
    ]


async def choose(
    client: httpx2.AsyncClient, token: str, fitting: Fitting, action: str, **changes: str
) -> str:
    """The page afterwards."""
    response = await save(client, token, choice_path(fitting), action=action, **changes)
    assert response.status_code == 303
    return (await client.get(response.headers["location"])).text


async def begin(fitting: Fitting, claimed: SubmissionClaim) -> None:
    document = (await fitting.shown()).document
    async with fitting.database.unit_of_work() as session:
        basis = await load_submission(session, claimed)
        assert basis is not None
        sent = SentAnswers(
            form=basis.form,
            settled=basis.settled,
            facts=(),
            resume_name="Asha Testperson - Resume.pdf",
            written_resume=document,
        )
        assert await begin_sending(session, claimed, sent, per_day=10)


async def test_a_fitted_resume_is_asked_for_checked_and_used(
    app: RunningApp, fitting: Fitting
) -> None:
    async with app.signed_in_client() as (client, token):
        before = (await client.get(path(fitting.job))).text
        asked = await choose(client, token, fitting, "fit")
        await fitting.make(REWORDED, BOTH_TRUE)
        ready = (await client.get(path(fitting.job))).text
        changes = (await client.get(choice_path(fitting))).text
        used = await choose(client, token, fitting, "use", seen=seen(changes), reworded="1")
        again = (await client.get(choice_path(fitting))).text

    assert HEADING in headings(before)
    assert "The resume you uploaded goes with this application." in before
    assert "Your resume is being fitted to this job." in asked
    assert "Use the resume I uploaded" in asked
    assert f'href="{choice_path(fitting)}"' in ready
    assert all(words in changes for words in (SMALL, LARGE, BETTER_SMALL, BETTER_LARGE))
    assert "Gardener at Example Park" in changes
    assert ticked(changes) == ["0", "1"]
    assert "The fitted resume goes with this application." in used
    assert "Written from your profile for this job" in used
    assert ticked(again) == ["1"]


async def test_the_whole_resume_can_be_read_before_and_after_it_was_sent(
    app: RunningApp, database: Database, fitting: Fitting
) -> None:
    await make(fitting)
    await fitting.use(0, 1)
    file_path = f"{path(fitting.job)}/resume.pdf"
    async with app.signed_in_client() as (client, _):
        before = await client.get(file_path)
        assert await approve_as_shown(database, fitting.job)
        await begin(fitting, await claim(database, fitting.job))
        await state(FullName(name="Robin Later"), database, fitting.job)
        after = await client.get(file_path)
        page = (await client.get(path(fitting.job))).text
        changes = await client.get(choice_path(fitting))

    assert before.headers["content-type"] == "application/pdf"
    assert before.headers["content-disposition"].startswith("attachment")
    assert BETTER_SMALL in (await read_resume(before.content)).text
    read = (await read_resume(after.content)).text
    assert "Asha Testperson" in read
    assert "Robin" not in read
    assert f'href="{file_path}"' in page
    assert changes.headers["location"] == path(fitting.job)


async def test_changes_the_person_did_not_see_are_shown_again(
    app: RunningApp, fitting: Fitting
) -> None:
    await make(fitting)
    async with app.signed_in_client() as (client, token):
        page = await choose(client, token, fitting, "use", seen="earlier")

    assert "Nothing was done, because this application has changed." in page
    assert "It is used only if you choose it." in page


async def test_only_another_resume_is_news_and_refused(
    app: RunningApp, database: Database, fitting: Fitting
) -> None:
    await make(fitting)
    async with app.signed_in_client() as (client, token):
        page = (await client.get(choice_path(fitting))).text
        words = {"seen": seen(page)}
        permission = WorkEligibility.for_market("us", authorized=True, needs_sponsorship=False)
        await state(permission, database, fitting.job)
        await save(
            client,
            token,
            f"{path(fitting.job)}/change?question={EMAIL.id}",
            **{field_name(EMAIL): "new@example.com"},
        )
        same = await client.get(f"{choice_path(fitting)}/news", params=words)
        used = await choose(client, token, fitting, "use", **words)
        news = await client.get(f"{choice_path(fitting)}/news", params=words)

    assert same.status_code == 204
    assert "Nothing was done" not in used
    assert "Your resume, fitted to this job, goes with this application." in used
    assert "This page has changed since you opened it." in news.text


async def test_a_resume_that_is_made_again_is_not_offered_while_a_question_is_open(
    app: RunningApp, database: Database, fitting: Fitting
) -> None:
    await make(fitting)
    await ask_in_form(database, fitting.job.posting_id, EMAIL, RESUME, PRONOUNS)
    async with database.unit_of_work() as session:
        await prepare_anew(session, fitting.job.posting_id, ())
    await prepare(database, fitting.settings, fitting.job, with_model=False)
    async with app.signed_in_client() as (client, _):
        current = (await client.get(path(fitting.job))).text
        await state(FullName(name="Robin Later"), database, fitting.job)
        outdated = (await client.get(path(fitting.job))).text

    assert "Needs your answers" in current
    assert "Check what changed" in current
    assert "Needs your answers" in outdated
    assert "Check what changed" not in outdated
    assert "It is made again where your profile has changed" in outdated


async def test_the_uploaded_resume_can_be_taken_after_all(
    app: RunningApp, fitting: Fitting
) -> None:
    await make(fitting)
    async with app.signed_in_client() as (client, token):
        page = await choose(client, token, fitting, "uploaded")

    assert "The resume you uploaded goes with this application." in page
    assert "Fit my resume to this job" in page


async def test_without_a_fitted_resume_there_is_nothing_to_check(
    app: RunningApp, fitting: Fitting
) -> None:
    async with app.signed_in_client() as (client, token):
        page = await client.get(choice_path(fitting))
        file = await client.get(f"{path(fitting.job)}/resume.pdf")
        forged = await save(client, token, choice_path(fitting), action="other")

    assert (page.status_code, page.headers["location"]) == (303, path(fitting.job))
    assert file.status_code == 404
    assert forged.status_code == 422


async def test_a_job_that_is_not_the_persons_has_no_resume(
    app: RunningApp, fitting: Fitting
) -> None:
    await make(fitting)
    unknown: UUID = uuid4()
    async with app.signed_in_client() as (client, token):
        answers = [
            await client.get(f"/applications/{unknown}/resume"),
            await client.get(f"/applications/{unknown}/resume.pdf"),
            await save(client, token, f"/applications/{unknown}/resume", action="fit"),
        ]

    assert [one.status_code for one in answers] == [404, 404, 404]


async def test_the_resume_arrives_on_the_open_page_and_is_chosen_with_the_keyboard(
    chromium: Browser, app: RunningApp, fitting: Fitting
) -> None:
    page = await open_signed_in(chromium, app, path(fitting.job))
    await tab_to(page, page.get_by_role("button", name="Fit my resume to this job"))
    await page.keyboard.press("Enter")
    await expect(page.get_by_role("status").get_by_text("being fitted")).to_be_visible()

    await fitting.make(REWORDED, BOTH_TRUE)
    await tab_to(page, page.get_by_role("link", name="Check what changed"))
    await page.keyboard.press("Enter")
    first = page.get_by_role("checkbox", name="Use the words for this job").first
    await expect(first).to_have_accessible_description(BETTER_LARGE)
    await tab_to(page, first)
    await page.keyboard.press("Space")
    await tab_to(page, page.get_by_role("button", name="Use this resume"))
    await page.keyboard.press("Enter")

    await expect(page.get_by_text("The fitted resume goes with")).to_be_visible()
    assert await fitting.points() == (BETTER_SMALL, LARGE)
    await page.close()


@pytest.mark.parametrize("width", [320, 768, 1440])
async def test_the_changes_fit_every_screen(
    chromium: Browser, app: RunningApp, fitting: Fitting, width: int
) -> None:
    await make(fitting)
    page = await open_signed_in(chromium, app, choice_path(fitting))
    await page.set_viewport_size({"width": width, "height": 800})

    for size in ("100%", "200%"):
        await page.evaluate("size => document.documentElement.style.fontSize = size", size)
        assert not await page.evaluate(SIDEWAYS)
    assert await page.evaluate(SMALL_TARGETS) == []
    await page.close()


async def test_an_open_page_of_changes_is_told_once_the_profile_is_another(
    chromium: Browser, app: RunningApp, database: Database, fitting: Fitting
) -> None:
    await make(fitting)
    page = await open_signed_in(chromium, app, choice_path(fitting))
    await state(FullName(name="Robin Later"), database, fitting.job)

    await expect(page.get_by_text("This page has changed since you opened it.")).to_be_visible()
    await page.get_by_role("link", name="Show it now").click()
    await expect(page.get_by_text("A resume was fitted to this job.")).to_be_visible()
    await expect(page.get_by_role("link", name="Check what changed")).to_have_count(0)
    await page.close()
