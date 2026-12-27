from itertools import product
from typing import Literal

import pytest

from applywell.schemas.profile import JOB_PREFERENCES_KIND, Markets, SkippableKind
from applywell.services.profile import save_user_fact, skip_questions
from tests.web.conftest import RunningApp, submit
from tests.web.resume_uploads import PATH, account_of, remove_shown, send_file

QUIET_LINE = "does not have your resume yet"
WORK_PATH = "/setup/work-eligibility"
type ResumeAnswer = Literal["open", "skipped", "stored"]


@pytest.mark.parametrize(
    ("basics", "answer", "work_done"),
    list(product((False, True), ("open", "skipped", "stored"), (False, True))),
)
async def test_setup_and_the_overview_agree_on_what_is_left(
    app: RunningApp, basics: bool, answer: ResumeAnswer, work_done: bool
) -> None:
    async with app.signed_in_client() as (client, token):
        account_id = await account_of(app)
        database = app.context.database
        if basics:
            await app.complete_basics()
        else:
            markets = Markets(markets=frozenset({"india"}))
            await save_user_fact(account_id, markets, database=database)
        if work_done:
            answered: set[SkippableKind] = {"work_eligibility_india", JOB_PREFERENCES_KIND}
            await skip_questions(account_id, answered, database=database)
        if answer == "skipped":
            await client.post(f"{PATH}/skip", data={"csrf_token": token})
        if answer == "stored":
            await send_file(client, token)
        start = (await client.get("/setup")).headers["location"]
        signed_in = await submit(app)
        overview = (await client.get("/")).text

    if not basics:
        expected = "/setup/basics"
    elif work_done:
        expected = "/"
    else:
        expected = PATH if answer == "open" else WORK_PATH
    assert start == expected
    assert signed_in.headers["location"] == "/setup"
    assert (QUIET_LINE in overview) is (basics and answer != "stored")


async def test_an_account_that_finished_setup_before_this_step_is_not_led_back(
    app: RunningApp,
) -> None:
    await app.complete_setup()

    async with app.signed_in_client() as (client, _):
        start = await client.get("/setup")
        overview = (await client.get("/")).text
        page = await client.get(PATH)

    assert start.headers["location"] == "/"
    assert QUIET_LINE in overview
    assert 'href="/profile/resume"' in overview
    assert page.status_code == 200


async def test_storing_a_resume_ends_the_skip(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        await app.complete_basics()
        await client.post(f"{PATH}/skip", data={"csrf_token": token})
        skipped = (await client.get("/setup")).headers["location"]
        await send_file(client, token)
        await remove_shown(client, token)
        removed = (await client.get("/setup")).headers["location"]

    assert (skipped, removed) == (WORK_PATH, PATH)


async def test_skipping_from_an_old_page_writes_nothing_once_a_resume_is_stored(
    app: RunningApp,
) -> None:
    async with app.signed_in_client() as (client, token):
        await app.complete_basics()
        await send_file(client, token)
        skipped = await client.post(f"{PATH}/skip", data={"csrf_token": token})
        await remove_shown(client, token)
        start = await client.get("/setup")

    assert skipped.status_code == 303
    assert start.headers["location"] == PATH
