import logging
from collections.abc import AsyncGenerator

import httpx2
import pytest
from sqlalchemy import func, select

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.models import AccountEmailRecord
from applywell.services.passwords import PasswordHashingUnavailableError
from applywell.services.setup_code import setup_code
from tests.account_mail import Mailroom, link_token, open_mailroom
from tests.smtp_server import MailServer
from tests.web.conftest import (
    EMAIL,
    PASSWORD,
    RunningApp,
    csrf_token,
    running_app,
    submit,
)
from tests.web.markup import element, elements

OTHER_PASSWORD = "seven quiet harbours at dawn"
OTHER_EMAIL = "other@example.com"
ENDED = "This link no longer works"


@pytest.fixture
async def mailroom(database: Database, settings: Settings) -> AsyncGenerator[Mailroom]:
    async with open_mailroom(database, settings) as opened:
        yield opened


async def send_form(client: httpx2.AsyncClient, path: str, **fields: str) -> httpx2.Response:
    page = await client.get(path)
    return await client.post(path, data=fields | {"csrf_token": csrf_token(page.text)})


async def sign_up_link(app: RunningApp, mailroom: Mailroom, email: str = EMAIL) -> str:
    await submit(app, "/signup", email)
    return f"/confirm-email?link={link_token(await mailroom.deliver_one())}"


async def reset_link(app: RunningApp, mailroom: Mailroom, email: str = EMAIL) -> str:
    async with app.client() as client:
        await send_form(client, "/forgot-password", email=email)
    return f"/reset-password?link={link_token(await mailroom.deliver_one())}"


async def emails_waiting(database: Database) -> int:
    async with database.unit_of_work() as session:
        return await session.scalar(select(func.count(AccountEmailRecord.id))) or 0


async def test_a_person_signs_up_confirms_their_address_and_is_signed_in(
    confirming_app: RunningApp, mailroom: Mailroom
) -> None:
    app = confirming_app
    signed_up = await submit(app, "/signup")
    assert signed_up.status_code == 200
    assert "Check your email" in signed_up.text
    assert EMAIL in signed_up.text
    assert "applywell_session" not in signed_up.headers.get("set-cookie", "")
    link = f"/confirm-email?link={link_token(await mailroom.deliver_one())}"

    async with app.client() as client:
        opened = await client.get(link)
        opened_again = await client.get(link)
        confirmed = await send_form(client, link, password=PASSWORD)
        overview = await client.get("/setup", follow_redirects=True)
        used = await client.get(link)
    signed_in = await submit(app)

    for page in (opened, opened_again):
        assert page.status_code == 200
        assert element(page.text, "email").attributes["value"] == EMAIL
        assert "readonly" in element(page.text, "email").attributes
    assert (confirmed.status_code, confirmed.headers["location"]) == (303, "/setup")
    assert overview.status_code == 200
    assert "Sign out" in overview.text
    assert ENDED in used.text
    assert signed_in.status_code == 303


async def test_sign_up_answers_alike_whether_or_not_the_address_is_taken(
    confirming_app: RunningApp, mailroom: Mailroom, database: Database
) -> None:
    await confirming_app.create_account()

    taken = await submit(confirming_app, "/signup", password=OTHER_PASSWORD)
    new = await submit(confirming_app, "/signup", OTHER_EMAIL, OTHER_PASSWORD)

    def shape(response: httpx2.Response, email: str) -> str:
        return response.text.replace(email, "").replace(csrf_token(response.text), "")

    assert (taken.status_code, new.status_code) == (200, 200)
    assert shape(taken, EMAIL) == shape(new, OTHER_EMAIL)
    assert taken.headers.keys() == new.headers.keys()
    arrived = {message["To"]: message["Subject"] for message in await mailroom.deliver()}
    assert "already have" in arrived[EMAIL]
    assert "Confirm" in arrived[OTHER_EMAIL]
    assert (await submit(confirming_app)).status_code == 303


async def test_signing_in_before_confirming_offers_a_new_link(
    confirming_app: RunningApp, mailroom: Mailroom
) -> None:
    await sign_up_link(confirming_app, mailroom)

    wrong = await submit(confirming_app, password=OTHER_PASSWORD)
    waiting = await submit(confirming_app)
    async with confirming_app.client() as client:
        await client.get("/login")
        again = await send_form(client, "/new-confirmation", email=EMAIL)

    assert wrong.status_code == 422
    assert "Confirm" not in wrong.text
    assert "Confirm your email address first" in waiting.text
    assert "applywell_session" not in waiting.headers.get("set-cookie", "")
    [form] = [item for item in elements(waiting.text) if item.tag == "form"]
    assert form.attributes["action"] == "/new-confirmation"
    assert again.status_code == 200
    assert "Confirm" in (await mailroom.deliver_one())["Subject"]


async def test_a_wrong_password_on_the_link_is_said_at_its_field_and_counted(
    confirming_settings: Settings, database: Database, mailroom: Mailroom
) -> None:
    settings = confirming_settings.model_copy(update={"login_max_attempts": 2})
    async with running_app(settings) as app:
        link = await sign_up_link(app, mailroom)
        async with app.client() as client:
            empty = await send_form(client, link, password="")
            wrong = [await send_form(client, link, password=OTHER_PASSWORD) for _ in range(3)]

    assert empty.status_code == 422
    assert "Enter your password." in empty.text
    assert [response.status_code for response in wrong] == [422, 422, 429]
    assert "That is not the password of this account" in wrong[0].text
    assert element(wrong[0].text, "password").attributes["aria-invalid"] == "true"
    assert "Too many attempts" in wrong[2].text


async def test_a_new_password_is_chosen_by_email(
    confirming_app: RunningApp, mailroom: Mailroom, database: Database
) -> None:
    app = confirming_app
    await app.create_account()
    async with app.signed_in_client() as (client, _):
        link = await reset_link(app, mailroom)
        weak = await send_form(client, link, password="short")
        # The page is open in a browser that is signed in, and the link still works there.
        changed = await send_form(client, link, password=OTHER_PASSWORD)
        login = await client.get(changed.headers["location"])
        used = await send_form_to_used_link(client, link)

    assert weak.status_code == 422
    assert "Use at least" in weak.text
    assert (changed.status_code, changed.headers["location"]) == (303, "/login?changed=1")
    assert "Your new password is saved" in login.text
    assert (used.status_code, ENDED in used.text) == (409, True)
    assert (await submit(app)).status_code == 422
    assert (await submit(app, password=OTHER_PASSWORD)).status_code == 303


async def send_form_to_used_link(client: httpx2.AsyncClient, link: str) -> httpx2.Response:
    token = csrf_token((await client.get("/login")).text)
    return await client.post(link, data={"password": OTHER_PASSWORD, "csrf_token": token})


async def test_a_new_password_closes_the_live_pages_of_the_account(
    confirming_app: RunningApp, mailroom: Mailroom
) -> None:
    app = confirming_app
    signed_in = await app.new_session()
    await app.create_account(OTHER_EMAIL)
    other = await app.new_session(OTHER_EMAIL)
    app.context.broker.subscribe(signed_in.session)
    app.context.broker.subscribe(other.session)
    link = await reset_link(app, mailroom)

    async with app.client() as client:
        await send_form(client, link, password=OTHER_PASSWORD)

    assert app.context.broker.subscriber_count == 1


@pytest.mark.parametrize("path", ["/forgot-password", "/new-confirmation"])
async def test_asking_for_a_link_never_says_whether_there_is_an_account(
    confirming_app: RunningApp, database: Database, path: str
) -> None:
    await confirming_app.create_account()
    async with confirming_app.client() as client:
        known = await send_form(client, path, email=EMAIL)
        unknown = await send_form(client, path, email=OTHER_EMAIL)

    assert (known.status_code, unknown.status_code) == (200, 200)
    assert "If there is an account for" in known.text
    assert known.text.replace(EMAIL, OTHER_EMAIL) == unknown.text
    assert await emails_waiting(database) == 1


@pytest.mark.parametrize("path", ["/forgot-password", "/new-confirmation"])
@pytest.mark.parametrize(
    ("typed", "problem"),
    [("", "Enter your email address."), ("person", "Enter a full email address")],
)
async def test_an_address_that_is_none_is_said_at_the_field(
    confirming_app: RunningApp, path: str, typed: str, problem: str
) -> None:
    async with confirming_app.client() as client:
        refused = await send_form(client, path, email=typed)

    assert refused.status_code == 422
    assert problem in refused.text
    assert element(refused.text, "email").attributes["aria-invalid"] == "true"


async def test_emails_to_one_address_are_limited_whoever_asks_and_however(
    confirming_settings: Settings, database: Database
) -> None:
    settings = confirming_settings.model_copy(update={"account_email_max_requests": 2})
    async with running_app(settings) as app:
        first = await submit(app, "/signup")
        async with app.client("127.0.0.2") as client:
            second = await send_form(client, "/forgot-password", email=EMAIL.upper())
            third = await send_form(client, "/new-confirmation", email=EMAIL)
            stranger = await send_form(client, "/new-confirmation", email=OTHER_EMAIL)
        fourth = await submit(app, "/signup")

    assert [response.status_code for response in (first, second, stranger)] == [200, 200, 200]
    assert (third.status_code, fourth.status_code) == (429, 429)
    assert "Too many attempts" in third.text
    assert "retry-after" in third.headers


async def test_one_computer_cannot_ask_for_many_addresses(
    confirming_settings: Settings, database: Database
) -> None:
    settings = confirming_settings.model_copy(update={"account_email_address_max_requests": 2})
    async with running_app(settings) as app, app.client() as client:
        statuses = [
            (
                await send_form(client, "/forgot-password", email=f"p{number}@example.com")
            ).status_code
            for number in range(3)
        ]

    assert statuses == [200, 200, 429]


@pytest.mark.parametrize("path", ["/confirm-email", "/reset-password"])
@pytest.mark.parametrize("query", ["", "?link=", "?link=unknown", "?link=%00%ff"])
async def test_a_link_that_does_not_work_leads_to_a_new_one(
    confirming_app: RunningApp, path: str, query: str
) -> None:
    async with confirming_app.client() as client:
        page = await client.get(path + query)

    assert ENDED in page.text
    again = "/new-confirmation" if path == "/confirm-email" else "/forgot-password"
    assert [item for item in elements(page.text) if item.attributes.get("href") == again]


async def test_a_page_that_is_too_old_keeps_its_link(
    confirming_app: RunningApp, mailroom: Mailroom
) -> None:
    link = await sign_up_link(confirming_app, mailroom)
    async with confirming_app.client() as client:
        stale = await client.post(link, data={"password": PASSWORD, "csrf_token": "old"})
        again = await client.get(stale.headers["location"])

    assert stale.status_code == 303
    assert "too old to use" in again.text
    assert element(again.text, "email").attributes["value"] == EMAIL


async def test_the_secret_of_a_link_is_never_logged(
    confirming_app: RunningApp, mailroom: Mailroom, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        link = await sign_up_link(confirming_app, mailroom)
        async with confirming_app.client() as client:
            await send_form(client, link, password=PASSWORD)
    served = [r.getMessage() for r in caplog.records if r.name == "uvicorn.access"]
    ours = [r.getMessage() for r in caplog.records if not r.name.startswith("httpx")]

    assert any('"GET /confirm-email HTTP/1.1" 200' in line for line in served)
    assert link.partition("link=")[2] not in "\n".join(ours)


async def test_the_page_says_when_emails_do_not_go_out(
    confirming_app: RunningApp, database: Database, settings: Settings
) -> None:
    before = await submit(confirming_app, "/signup")
    server = MailServer(replies={"MAIL": "553 5.1.0 not yours"})
    async with open_mailroom(database, settings, server) as mailroom:
        await mailroom.deliver()
    after = await submit(confirming_app, "/signup")

    assert "did not go out" not in before.text
    assert "did not go out" in after.text


@pytest.mark.parametrize("path", ["/forgot-password", "/new-confirmation"])
async def test_local_mode_sends_no_email(app: RunningApp, database: Database, path: str) -> None:
    await app.create_account()
    async with app.client() as client:
        page = await client.get(path)
        token = csrf_token((await client.get("/login")).text)
        pressed = await client.post(path, data={"email": EMAIL, "csrf_token": token})

    if path == "/forgot-password":
        assert "python -m applywell.new_password_link" in page.text
    else:
        assert page.headers["location"] == "/login"
    assert pressed.status_code == 303
    assert await emails_waiting(database) == 0


async def test_without_redis_no_email_is_sent_and_no_link_used(
    confirming_settings: Settings, database: Database, mailroom: Mailroom
) -> None:
    async with running_app(confirming_settings) as app:
        link = await sign_up_link(app, mailroom)
    unreachable = confirming_settings.model_copy(update={"redis_port": 1})
    async with running_app(unreachable) as app, app.client() as client:
        asked = await send_form(client, "/forgot-password", email=EMAIL)
        confirmed = await send_form(client, link, password=PASSWORD)

    assert (asked.status_code, confirmed.status_code) == (503, 503)
    assert "No email was sent" in asked.text
    assert await emails_waiting(database) == 0


async def test_a_password_that_cannot_be_hashed_now_leaves_the_link(
    confirming_app: RunningApp, mailroom: Mailroom, monkeypatch: pytest.MonkeyPatch
) -> None:
    await confirming_app.create_account()
    link = await reset_link(confirming_app, mailroom)

    async def fail(*_: object) -> None:
        raise PasswordHashingUnavailableError

    async with confirming_app.client() as client:
        with monkeypatch.context() as patched:
            patched.setattr("applywell.services.account_links.hash_password", fail)
            refused = await send_form(client, link, password=OTHER_PASSWORD)
        changed = await send_form(client, link, password=OTHER_PASSWORD)

    assert refused.status_code == 503
    assert "Your password was not changed" in refused.text
    assert changed.status_code == 303


@pytest.fixture
async def guarded_app(
    confirming_settings: Settings, database: Database
) -> AsyncGenerator[RunningApp]:
    settings = confirming_settings.model_copy(update={"sign_up": None})
    async with running_app(settings) as running:
        yield running


async def sign_up_with_code(app: RunningApp, code: str, email: str = EMAIL) -> httpx2.Response:
    async with app.client() as client:
        return await send_form(client, "/signup", email=email, password=PASSWORD, setup_code=code)


async def test_the_first_account_of_a_server_needs_its_setup_code(
    guarded_app: RunningApp, mailroom: Mailroom, database: Database
) -> None:
    code = setup_code(guarded_app.settings.secret_key)

    missing = await sign_up_with_code(guarded_app, "")
    wrong = await sign_up_with_code(guarded_app, "ABCD-EFGH")
    assert await emails_waiting(database) == 0
    right = await sign_up_with_code(guarded_app, code)

    assert (missing.status_code, wrong.status_code, right.status_code) == (422, 422, 200)
    assert "Enter the setup code." in missing.text
    assert "python -m applywell.show_setup_code" in missing.text
    assert "not the setup code" in wrong.text
    assert element(wrong.text, "setup_code").attributes["value"] == "ABCD-EFGH"
    assert code not in missing.text + wrong.text
    assert "Check your email" in right.text


async def test_a_mistyped_address_does_not_use_up_the_only_account(
    guarded_app: RunningApp, mailroom: Mailroom
) -> None:
    code = setup_code(guarded_app.settings.secret_key)
    mistyped = await sign_up_with_code(guarded_app, code, "persn@example.com")
    await mailroom.deliver()
    await sign_up_with_code(guarded_app, code)
    link = f"/confirm-email?link={link_token(await mailroom.deliver_one())}"
    async with guarded_app.client() as client:
        confirmed = await send_form(client, link, password=PASSWORD)
    async with guarded_app.client() as client:
        closed = await client.get("/signup")

    assert "Use another email address" in mistyped.text
    assert confirmed.status_code == 303
    assert "An account already exists" in closed.text


async def test_where_anyone_may_join_no_setup_code_is_asked_for(
    confirming_app: RunningApp, app: RunningApp, first_account_app: RunningApp
) -> None:
    for running in (confirming_app, app, first_account_app):
        async with running.client() as client:
            assert "setup_code" not in (await client.get("/signup")).text
