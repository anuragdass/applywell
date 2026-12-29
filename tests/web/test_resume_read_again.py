import math
import re
from collections.abc import Callable
from uuid import UUID, uuid4

import httpx2
import pytest

from applywell.config import Settings
from applywell.db import resumes
from applywell.db.connection import Database
from applywell.schemas.resumes import ResumeProblem
from applywell.schemas.stored_resumes import ReadingFailure, ResumeState, ResumeSummary
from applywell.services.rate_limit import AttemptLimitsUnavailableError
from applywell.web.resume_wording import (
    NOT_READ_OUTDATED,
    NOT_READ_REMOVED,
    NOT_READ_REPLACED,
    READ_AGAIN,
    READ_AGAIN_NOT_COUNTED,
    too_many_sentence,
)
from tests.web.conftest import RunningApp, running_app
from tests.web.markup import element
from tests.web.resume_uploads import HTMX, PATH, WORD, remove_shown, send_file, stored
from tests.web.test_account_isolation import OTHER_EMAIL
from tests.web.test_resume_live import claim, fail, fetch
from tests.web.test_resume_upload import shown

READ_AGAIN_PATH = f"{PATH}/read-again"
FORM = 'id="resume-read-again-form"'
FIELDS = re.compile(r'name="(resume_id|uploaded_at)" value="([^"]+)"')


async def page_fields(client: httpx2.AsyncClient) -> dict[str, str]:
    page = (await client.get(PATH)).text
    form = page[page.index(FORM) :]
    return dict(FIELDS.findall(form[: form.index("</form>")]))


async def press(client: httpx2.AsyncClient, token: str, fields: dict[str, str]) -> httpx2.Response:
    return await client.post(READ_AGAIN_PATH, data={"csrf_token": token, **fields})


async def failed_resume(client: httpx2.AsyncClient, app: RunningApp, token: str) -> ResumeSummary:
    await send_file(client, token)
    await fail(app, await claim(app))
    kept = await stored(app)
    assert kept is not None
    return kept


@pytest.mark.parametrize(
    ("failure", "offered"),
    [(None, False), (ReadingFailure.AI_UNUSABLE, True), (ResumeProblem.DAMAGED, False)],
)
async def test_the_button_is_there_only_when_reading_again_is_allowed(
    app: RunningApp, failure: ReadingFailure | ResumeProblem | None, offered: bool
) -> None:
    async with app.signed_in_client() as (client, token):
        await send_file(client, token)
        if failure:
            held = await claim(app)
            async with app.context.database.unit_of_work() as session:
                await resumes.fail_resume_reading(session, held, failure)
        page = (await client.get(PATH)).text

    assert (FORM in page) is offered
    sending = element(page, "resume-shown").attributes["data-variant"]
    assert (sending == "primary") is (failure is ResumeProblem.DAMAGED)
    assert (READ_AGAIN in page) is offered


async def test_pressing_it_queues_the_same_file_and_shows_it_waiting(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        before = await failed_resume(client, app, token)
        fields = await page_fields(client)
        first = await press(client, token, fields)
        queued = await stored(app)
        second = await press(client, token, fields)
        page = shown((await client.get(second.headers["location"])).text)
        update = await fetch(client, shown=True)

    assert (first.status_code, first.headers["location"]) == (303, PATH)
    assert (second.status_code, second.headers["location"]) == (303, PATH)
    assert queued is not None
    assert (queued.state, queued.uploaded_at) == (ResumeState.WAITING, before.uploaded_at)
    assert await stored(app) == queued
    assert "Waiting to be read" in page
    assert FORM not in page
    assert FORM not in update.text


async def test_the_live_update_brings_the_button_with_the_current_id(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        kept = await failed_resume(client, app, token)
        update = await fetch(client, shown=True)

    assert FORM in update.text
    assert dict(FIELDS.findall(update.text))["resume_id"] == str(kept.id)


async def test_an_old_page_of_a_replaced_file_changes_nothing_and_says_why(
    app: RunningApp,
) -> None:
    async with app.signed_in_client() as (client, token):
        await failed_resume(client, app, token)
        old = await page_fields(client)
        await send_file(client, token, WORD, "second.docx")
        await fail(app, await claim(app))
        replacement = await stored(app)
        refused = await press(client, token, old)
        page = shown((await client.get(refused.headers["location"])).text)

    assert refused.status_code == 303
    assert await stored(app) == replacement
    assert NOT_READ_REPLACED in page


async def test_an_old_page_of_the_same_file_changes_nothing_and_says_why(
    app: RunningApp,
) -> None:
    async with app.signed_in_client() as (client, token):
        await failed_resume(client, app, token)
        old = await page_fields(client)
        await press(client, token, old)
        await fail(app, await claim(app))
        current = await stored(app)
        refused = await press(client, token, old)
        page = shown((await client.get(refused.headers["location"])).text)

    assert await stored(app) == current
    assert NOT_READ_OUTDATED in page


async def test_one_account_cannot_have_anothers_resume_read(app: RunningApp) -> None:
    async with (
        app.signed_in_client() as (client, token),
        app.signed_in_client(OTHER_EMAIL) as (other, other_token),
    ):
        owners = await failed_resume(client, app, token)
        response = await press(other, other_token, await page_fields(client))

    assert response.status_code == 303
    assert await stored(app) == owners


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"resume_id": str(uuid4())},
        {"resume_id": "not-an-id", "uploaded_at": "2026-01-01T00:00:00+00:00"},
        {"resume_id": str(uuid4()), "uploaded_at": "yesterday"},
        {"resume_id": str(uuid4()), "uploaded_at": "2026-01-01T00:00:00"},
    ],
)
async def test_a_request_that_is_not_whole_is_turned_away(
    app: RunningApp, fields: dict[str, str]
) -> None:
    async with app.signed_in_client() as (client, token):
        kept = await failed_resume(client, app, token)
        response = await press(client, token, fields)

    assert response.status_code == 422
    assert await stored(app) == kept


async def test_it_needs_the_csrf_token_and_a_session(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        kept = await failed_resume(client, app, token)
        fields = await page_fields(client)
        forged = await press(client, "wrong", fields)
        by_link = await client.get(READ_AGAIN_PATH)
        client.cookies.clear()
        signed_out = await press(client, token, fields)

    assert (forged.status_code, by_link.status_code) == (403, 405)
    assert (signed_out.status_code, signed_out.headers["location"]) == (303, "/login")
    assert await stored(app) == kept


async def test_requests_count_with_uploads_and_over_the_limit_nothing_is_queued(
    app_settings: Callable[..., Settings], database: Database
) -> None:
    async with (
        running_app(app_settings(resume_upload_max_attempts=2)) as app,
        app.signed_in_client() as (client, token),
    ):
        await failed_resume(client, app, token)
        await press(client, token, await page_fields(client))
        await fail(app, await claim(app))
        kept = await stored(app)
        refused = await press(client, token, await page_fields(client))
        upload = await send_file(client, token, WORD, "second.docx", headers=HTMX)

        assert await stored(app) == kept

    assert refused.status_code == 429
    wait = int(refused.headers["Retry-After"])
    assert 3500 < wait <= 3600
    assert too_many_sentence(math.ceil(wait)) in shown(refused.text)
    assert upload.status_code == 429


async def test_a_request_that_cannot_be_counted_queues_nothing(
    app: RunningApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unreachable(_: UUID) -> None:
        raise AttemptLimitsUnavailableError("ConnectionError")

    async with app.signed_in_client() as (client, token):
        kept = await failed_resume(client, app, token)
        monkeypatch.setattr(app.context.attempt_limits, "count_resume_reading", unreachable)
        response = await press(client, token, await page_fields(client))

    assert response.status_code == 503
    assert READ_AGAIN_NOT_COUNTED in shown(response.text)
    assert await stored(app) == kept


@pytest.mark.parametrize("answer", ["asked", "over the limit", "not counted"])
async def test_an_old_page_of_a_removed_resume_says_why_nothing_happened(
    app_settings: Callable[..., Settings],
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
) -> None:
    async def unreachable(_: UUID) -> None:
        raise AttemptLimitsUnavailableError("ConnectionError")

    attempts = 1 if answer == "over the limit" else 20
    async with (
        running_app(app_settings(resume_upload_max_attempts=attempts)) as app,
        app.signed_in_client() as (client, token),
    ):
        await failed_resume(client, app, token)
        old = await page_fields(client)
        await remove_shown(client, token)
        if answer == "not counted":
            monkeypatch.setattr(app.context.attempt_limits, "count_resume_reading", unreachable)
        response = await press(client, token, old)
        if response.status_code == 303:
            response = await client.get(response.headers["location"])

        assert await stored(app) is None

    status, sentence = {
        "asked": (200, NOT_READ_REMOVED),
        "over the limit": (429, "Too many files have been sent or read again."),
        "not counted": (503, READ_AGAIN_NOT_COUNTED),
    }[answer]
    assert response.status_code == status
    page = shown(response.text)
    assert sentence in page
    assert FORM not in page
    assert 'data-announce="Your resume was removed." hidden' not in response.text


async def test_a_removal_is_not_spoken_of_once_a_file_is_stored_again(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        await send_file(client, token)
        page = shown((await client.get(f"{PATH}?notice=not_read_removed")).text)

    assert NOT_READ_REMOVED not in page
