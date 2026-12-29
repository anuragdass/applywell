import httpx2
import pytest

from tests.web.conftest import EMAIL, RunningApp, csrf_token, submit_access_form

ON_PATH = "/settings/alerts/email"
OFF_PATH = "/settings/alerts/email/off"
OTHER_EMAIL = "other@example.com"
OFFER = "Email me"
STOP = "Stop emailing me"


async def press(client: httpx2.AsyncClient, path: str) -> httpx2.Response:
    page = await client.get("/settings/alerts")
    return await client.post(path, data={"csrf_token": csrf_token(page.text)})


async def test_emails_are_turned_on_and_off_again(confirming_app: RunningApp) -> None:
    async with confirming_app.signed_in_client() as (client, _):
        before = await client.get("/settings/alerts")
        turned_on = await press(client, ON_PATH)
        on = await client.get(turned_on.headers["location"])
        twice = await press(client, ON_PATH)
        turned_off = await press(client, OFF_PATH)
        off = await client.get(turned_off.headers["location"])

    assert OFFER in before.text
    assert STOP not in before.text
    assert [answer.status_code for answer in (turned_on, twice, turned_off)] == [303] * 3
    assert "You now get an email when an application needs you." in on.text
    assert STOP in on.text
    assert OFFER not in on.text
    assert EMAIL in on.text
    assert "You get no more alerts by email." in off.text
    assert OFFER in off.text


async def test_each_account_chooses_for_itself(confirming_app: RunningApp) -> None:
    await confirming_app.create_account(OTHER_EMAIL)
    async with confirming_app.signed_in_client() as (client, _):
        await press(client, ON_PATH)
    async with confirming_app.client() as client:
        form = await client.get("/login")
        await submit_access_form(client, csrf_token(form.text), email=OTHER_EMAIL)
        page = await client.get("/settings/alerts")

    assert OFFER in page.text


async def test_local_mode_offers_no_emails(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, _):
        page = await client.get("/settings/alerts")
        refused = await press(client, ON_PATH)

    assert OFFER not in page.text
    assert refused.status_code == 404


@pytest.mark.parametrize("path", [ON_PATH, OFF_PATH])
async def test_a_change_needs_the_forms_token(confirming_app: RunningApp, path: str) -> None:
    async with confirming_app.signed_in_client() as (client, _):
        assert (await client.post(path)).status_code == 403


@pytest.mark.parametrize("path", [ON_PATH, OFF_PATH])
async def test_an_address_left_in_the_bar_leads_back_to_the_settings(
    confirming_app: RunningApp, path: str
) -> None:
    async with confirming_app.signed_in_client() as (client, _):
        opened = await client.get(path)

    assert (opened.status_code, opened.headers["location"]) == (303, "/settings/alerts")
