from uuid import UUID, uuid4

import httpx2
import pytest
from sqlalchemy import func

from applywell.config import Settings
from applywell.db.autopilot import read_autopilot
from applywell.db.connection import Database
from applywell.db.job_decisions import choose_for_the_person
from applywell.db.models import SubmissionRecord
from applywell.schemas.applications import WantedJob
from applywell.schemas.autopilot import Autopilot
from applywell.services.job_decisions import decide_on_job
from applywell.web.autopilot_form import amounts_up_to
from tests.db.test_autopilot import switch_on
from tests.db.test_submissions import claim, end, records
from tests.graphs.test_application import EMAIL, ai
from tests.services.test_open_jobs import add_board, add_job
from tests.web.conftest import RunningApp
from tests.web.markup import element, elements
from tests.web.test_applications import OTHER_PERSON, ask, job, path, want
from tests.web.test_sending import act, begin, offered

__all__ = ["ai", "job"]

PATH = "/settings/autopilot"
CHOICES = {"per_day": "3", "may_miss": "1", "understood": "yes"}
NEEDED = 10


async def earn(database: Database, account_id: UUID, sent: int = NEEDED) -> None:
    board_id = await add_board(database, f"board-{uuid4()}", "Far Farm")
    ids = [await add_job(database, board_id, f"Job {number}") for number in range(sent)]
    async with database.unit_of_work() as session:
        session.add_all(
            SubmissionRecord(
                account_id=account_id,
                posting_id=posting_id,
                state="sent",
                begun_at=func.now(),
                ended_at=func.now(),
                sent={},
            )
            for posting_id in ids
        )


async def saved(database: Database, account_id: UUID) -> Autopilot | None:
    async with database.unit_of_work() as session:
        return await read_autopilot(session, account_id)


async def post(client: httpx2.AsyncClient, token: str, **fields: str) -> httpx2.Response:
    return await client.post(PATH, data={"csrf_token": token, **fields})


@pytest.fixture
async def account(app: RunningApp) -> UUID:
    await app.complete_setup()
    return await app.create_account()


async def test_it_is_explained_but_cannot_be_turned_on_before_it_is_earned(
    app: RunningApp, database: Database, account: UUID
) -> None:
    await earn(database, account, NEEDED - 1)
    async with app.signed_in_client() as (client, token):
        settings, overview = (await client.get("/settings")).text, (await client.get("/")).text
        page = (await client.get(PATH)).text
        refused = await post(client, token, **CHOICES)

    sentence = "once 10 applications that you approved yourself have been sent. So far: 9."
    assert "Not available yet: 9 of 10 sent" in settings
    assert sentence in page
    assert "Autopilot is not available yet" in page
    assert "autopilot-form" not in page
    assert "utopilot" not in overview
    assert (refused.status_code, refused.headers["location"]) == (303, PATH)
    assert await saved(database, account) is None


async def test_it_is_turned_on_changed_and_turned_off(
    app: RunningApp, database: Database, account: UUID
) -> None:
    await earn(database, account)
    async with app.signed_in_client() as (client, token):
        before = (await client.get("/")).text
        turned_on = await post(client, token, **CHOICES)
        page = (await client.get(turned_on.headers["location"])).text
        overview = (await client.get("/")).text
        changed = await post(client, token, per_day="1", may_miss="0")
        rules = await saved(database, account)
        turned_off = await client.post(f"{PATH}/off", data={"csrf_token": token})
        off = (await client.get(turned_off.headers["location"])).text

    assert "Set up autopilot" in before
    assert turned_on.headers["location"] == f"{PATH}?done=on"
    assert "Autopilot is on. Applications that already wait" in page
    assert "It sends up to 3 applications a day" in page
    assert "Turn off autopilot" in page
    assert 'name="understood"' not in page
    assert "It sends up to 3 applications a day" in overview
    assert changed.headers["location"] == f"{PATH}?done=saved"
    assert rules == Autopilot(turned_on=True, per_day=1, may_miss=0)
    assert "waits for your approval" in off
    assert "Turn on autopilot" in off
    assert await saved(database, account) == Autopilot(turned_on=False, per_day=1, may_miss=0)


@pytest.mark.parametrize(
    ("wrong", "said"),
    [
        (("per_day", ""), "Choose how many applications may be sent in a day."),
        (("per_day", "11"), "Choose how many applications may be sent in a day."),
        (("per_day", "-1"), "Choose how many applications may be sent in a day."),
        (("may_miss", ""), "Choose how well a job has to fit."),
        (("may_miss", "3"), "Choose how well a job has to fit."),
        (("understood", ""), "Tick this box if applications may be sent"),
    ],
)
async def test_every_choice_has_to_be_made_and_the_others_are_kept(
    app: RunningApp, database: Database, account: UUID, wrong: tuple[str, str], said: str
) -> None:
    field, value = wrong
    await earn(database, account)
    async with app.signed_in_client() as (client, token):
        response = await post(client, token, **(CHOICES | {field: value}))

    page = response.text
    assert response.status_code == 422
    assert said in page
    assert ("checked" in element(page, "understood").attributes) == (field != "understood")
    assert ("checked" in element(page, "may_miss-option-2").attributes) == (field != "may_miss")
    assert ('<option value="3" selected>' in page) == (field != "per_day")
    assert await saved(database, account) is None


async def test_a_change_needs_a_token_and_a_session(
    app: RunningApp, database: Database, account: UUID
) -> None:
    await earn(database, account)
    async with app.signed_in_client() as (client, _):
        assert (await post(client, "wrong", **CHOICES)).status_code == 403
        assert (await client.get(f"{PATH}/off")).headers["location"] == PATH
    async with app.client() as stranger:
        assert (await stranger.get(PATH)).status_code == 303
    assert await saved(database, account) is None


async def test_another_accounts_autopilot_stays_as_it_is(
    app: RunningApp, database: Database, account: UUID
) -> None:
    await earn(database, account)
    await switch_on(database, account)
    await app.create_account(OTHER_PERSON)
    async with app.signed_in_client(OTHER_PERSON) as (other, token):
        page = (await other.get(PATH)).text
        await other.post(f"{PATH}/off", data={"csrf_token": token})

    assert "So far: 0." in page
    found = await saved(database, account)
    assert found is not None
    assert found.turned_on


@pytest.mark.parametrize(
    ("most", "offered_amounts"),
    [(1, [1]), (4, [1, 2, 3, 4]), (10, [1, 2, 3, 5, 10]), (100, [1, 2, 3, 5, 10, 20, 50, 100])],
)
def test_no_more_is_offered_than_the_installation_sends(
    most: int, offered_amounts: list[int]
) -> None:
    amounts = amounts_up_to(most)

    assert list(amounts) == [str(one) for one in offered_amounts]
    assert amounts["1"] == "1 application a day"


async def test_pages_say_what_autopilot_did(
    app: RunningApp, database: Database, ai: Settings, account: UUID
) -> None:
    await switch_on(database, account)
    wanted = await chosen_by_autopilot(app, database)
    await ask(database, ai, wanted, EMAIL)
    async with app.signed_in_client() as (client, token):
        waiting = (await client.get(path(wanted))).text
        listed = (await client.get("/applications")).text
        held = await act(client, token, wanted, "withdraw")
        await act(client, token, wanted, "approve")
        approved = (await client.get(path(wanted))).text

    assert "Autopilot chose this job for you." in waiting
    assert "Autopilot has approved this application" in waiting
    assert offered(waiting) == ["withdraw"]
    assert "By autopilot" in listed
    assert "Waiting for your approval" in held
    assert "You have approved this application" in approved


async def chosen_by_autopilot(app: RunningApp, database: Database) -> WantedJob:
    wanted = await want(app, database, "Gardener")
    await decide_on_job(wanted.account_id, wanted.posting_id, "undo", database=database)
    async with database.unit_of_work() as session:
        assert await choose_for_the_person(session, wanted.account_id, wanted.posting_id)
    return wanted


async def test_what_autopilot_sent_says_so(
    app: RunningApp, database: Database, ai: Settings, account: UUID, job: WantedJob
) -> None:
    await switch_on(database, account)
    await ask(database, ai, job, EMAIL)
    claimed = await claim(database, job)
    await begin(database, claimed)
    await end(database, claimed, "sent")
    async with app.signed_in_client() as (client, _):
        page = (await client.get(path(job))).text
        listed = (await client.get("/applications")).text

    assert "Autopilot sent this application on" in page
    assert "Autopilot chose this job" not in page
    assert "By autopilot, " in listed
    assert not skip_forms(page)


async def test_a_job_is_given_up_from_its_application(
    app: RunningApp, database: Database, ai: Settings, account: UUID, job: WantedJob
) -> None:
    await switch_on(database, account)
    await ask(database, ai, job, EMAIL)
    async with app.signed_in_client() as (client, token):
        [action] = skip_forms((await client.get(path(job))).text)
        fields = {"csrf_token": token, "decision": "skip"}
        skipped = await client.post(action, data=fields)
        after = (await client.get(skipped.headers["location"])).text
        gone = await client.get(path(job))

    assert skipped.status_code == 303
    assert "Undo" in after
    assert gone.status_code == 404
    assert await records(database) == []


def skip_forms(page: str) -> list[str]:
    return [
        item.attributes["action"] or ""
        for item in elements(page)
        if item.attributes.get("id") == "skip-form"
    ]
