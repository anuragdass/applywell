import logging
from collections.abc import AsyncGenerator, Callable

import httpx2
import pytest
from playwright.async_api import Browser, expect
from pydantic import SecretStr

from applywell.clients.personal_mail import MailboxSignInError, PersonalMail
from applywell.config import Settings
from applywell.db.connected_mailboxes import find_sealed_password
from applywell.db.connection import Database
from applywell.schemas.connected_mailbox import GMAIL, MailboxSignIn, MailServer, SignInProblem
from applywell.services.passwords import PasswordHashingUnavailableError
from tests.web.conftest import EMAIL, PASSWORD, RunningApp, csrf_token, running_app
from tests.web.markup import element
from tests.web.test_check_browser import OVERLAPPING_TARGETS, SMALL_TARGETS, open_signed_in, tab_to
from tests.web.test_fields_browser import SIDEWAYS
from tests.web.test_resume_browser import press

KEY = SecretStr("an-encryption-key-for-the-tests-of-mailboxes")
OTHER_KEY = SecretStr("another-encryption-key-that-came-afterwards")
ADDRESS = "asha.kumar@example.com"
APP_PASSWORD = "abcd efgh ijkl mnop"
OTHER_EMAIL = "other@example.com"
WRONG_PASSWORD = "not the password"
PATH = "/settings/mailbox"
OWN_SERVER = {"host": "Mail.Example.com", "port": "587"}


class MailServers:
    """Stands in for every mail server, and lets in whoever asks unless a test says otherwise."""

    def __init__(self) -> None:
        self.asked: list[MailboxSignIn] = []
        self.problem: SignInProblem | None = None

    async def check_sign_in(self, _: PersonalMail, mailbox: MailboxSignIn) -> None:
        self.asked.append(mailbox)
        if self.problem:
            raise MailboxSignInError(self.problem)


@pytest.fixture(autouse=True)
def servers(monkeypatch: pytest.MonkeyPatch) -> MailServers:
    servers = MailServers()

    async def check_sign_in(client: PersonalMail, mailbox: MailboxSignIn) -> None:
        await servers.check_sign_in(client, mailbox)

    monkeypatch.setattr(PersonalMail, "check_sign_in", check_sign_in)
    return servers


@pytest.fixture
async def keyed_app(
    app_settings: Callable[..., Settings], database: Database
) -> AsyncGenerator[RunningApp]:
    async with running_app(app_settings(encryption_keys=(KEY,))) as running:
        yield running


async def connect(client: httpx2.AsyncClient, **changed: str) -> httpx2.Response:
    page = await client.get(PATH)
    fields = {"address": ADDRESS, "app_password": APP_PASSWORD, "current_password": PASSWORD}
    token = {"csrf_token": csrf_token(page.text)}
    return await client.post(PATH, data=fields | changed | token)


def another_is_open(page: str) -> bool:
    before = page.split("Use another mailbox", maxsplit=1)[0]
    return " open" in before.rsplit("<details", maxsplit=1)[-1].split(">", maxsplit=1)[0]


async def sealed_password(app: RunningApp, email: str = EMAIL) -> bytes | None:
    account_id = await app.create_account(email)
    async with app.context.database.unit_of_work() as session:
        return await find_sealed_password(session, account_id)


async def test_a_gmail_mailbox_is_connected_with_its_app_password(
    keyed_app: RunningApp, servers: MailServers, caplog: pytest.LogCaptureFixture
) -> None:
    async with keyed_app.signed_in_client() as (client, _):
        with caplog.at_level(logging.DEBUG):
            connected = await connect(client)
        settings = await client.get(connected.headers["location"])
        page = await client.get(PATH)

    assert (connected.status_code, connected.headers["location"]) == (
        303,
        "/settings?done=mailbox",
    )
    [asked] = servers.asked
    assert (asked.address, asked.server) == (ADDRESS, GMAIL)
    assert asked.app_password.get_secret_value() == "abcdefghijklmnop"
    assert "Sent after you read each one" in settings.text
    assert ADDRESS in page.text
    assert "Disconnect" in page.text
    assert element(page.text, "host").attributes.get("value", "") == ""
    for shown in (settings.text, page.text, caplog.text):
        assert "abcdefghijklmnop" not in shown
        assert APP_PASSWORD not in shown
    assert ADDRESS not in caplog.text
    sealed = await sealed_password(keyed_app)
    assert sealed
    assert b"abcdefghijklmnop" not in sealed


async def test_a_mailbox_elsewhere_keeps_its_password_as_typed(
    keyed_app: RunningApp, servers: MailServers
) -> None:
    async with keyed_app.signed_in_client() as (client, _):
        assert (await connect(client, **OWN_SERVER)).status_code == 303
        page = await client.get(PATH)

    [asked] = servers.asked
    assert asked.server == MailServer(host="mail.example.com", port=587)
    assert asked.app_password.get_secret_value() == APP_PASSWORD
    assert element(page.text, "host").attributes["value"] == "mail.example.com"


async def test_another_mailbox_takes_the_place_of_the_first(keyed_app: RunningApp) -> None:
    async with keyed_app.signed_in_client() as (client, _):
        await connect(client)
        before = await sealed_password(keyed_app)
        await connect(client, address="second@example.com", **OWN_SERVER)
        page = await client.get(PATH)

    assert "second@example.com" in page.text
    assert ADDRESS not in page.text
    assert await sealed_password(keyed_app) != before


async def test_disconnecting_deletes_the_password(keyed_app: RunningApp) -> None:
    async with keyed_app.signed_in_client() as (client, token):
        await connect(client)
        gone = await client.post(f"{PATH}/disconnect", data={"csrf_token": token})
        settings = await client.get(gone.headers["location"])
        again = await client.post(f"{PATH}/disconnect", data={"csrf_token": token})

    assert gone.headers["location"] == "/settings?done=no-mailbox"
    assert ADDRESS not in settings.text
    assert again.status_code == 303
    assert await sealed_password(keyed_app) is None


async def test_a_mailbox_belongs_to_one_account(keyed_app: RunningApp) -> None:
    async with keyed_app.signed_in_client() as (client, _):
        await connect(client)
    async with keyed_app.signed_in_client(OTHER_EMAIL) as (client, token):
        page = await client.get(PATH)
        await client.post(f"{PATH}/disconnect", data={"csrf_token": token})

    assert ADDRESS not in page.text
    assert await sealed_password(keyed_app)
    assert await sealed_password(keyed_app, OTHER_EMAIL) is None


@pytest.mark.parametrize(
    ("changed", "field", "said"),
    [
        ({"address": ""}, "address", "Enter a full email address"),
        ({"address": "no-at-sign"}, "address", "Enter a full email address"),
        ({"app_password": "  "}, "app_password", "Enter the app password of this mailbox."),
        ({"host": "10.0.0.5"}, "host", "Enter only the name of the server"),
        ({"host": "https://mail.example.com"}, "host", "Enter only the name of the server"),
        (
            {"current_password": ""},
            "current_password",
            "Enter the password of your Applywell",
        ),
        (
            {"current_password": WRONG_PASSWORD},
            "current_password",
            "not the password of your",
        ),
    ],
)
async def test_what_is_wrong_is_said_at_its_field_and_nobody_is_asked(
    keyed_app: RunningApp, servers: MailServers, changed: dict[str, str], field: str, said: str
) -> None:
    async with keyed_app.signed_in_client() as (client, _):
        refused = await connect(client, **changed)

    assert refused.status_code == 422
    assert said in refused.text
    assert element(refused.text, field).attributes["aria-invalid"] == "true"
    assert element(refused.text, "address").attributes.get("value", "") == changed.get(
        "address", ADDRESS
    )
    for password in ("app_password", "current_password"):
        assert "value" not in element(refused.text, password).attributes
    assert servers.asked == []
    assert await sealed_password(keyed_app) is None


async def test_everything_that_is_wrong_is_said_at_once(keyed_app: RunningApp) -> None:
    async with keyed_app.signed_in_client() as (client, _):
        refused = await connect(client, address="", app_password="", host="x", current_password="")

    for field in ("address", "app_password", "host", "current_password"):
        assert element(refused.text, field).attributes["aria-invalid"] == "true"
    assert "Your mailbox has not been connected." in refused.text


@pytest.mark.parametrize(
    ("problem", "server", "answer"),
    [
        ("refused", {}, (422, "It is not the password you sign in to Google with.")),
        ("refused", OWN_SERVER, (422, "did not accept this address with this app password.")),
        ("no_answer", {}, (503, "Gmail did not answer.")),
        ("unknown_server", OWN_SERVER, (422, "There is no server with this name.")),
        ("private_server", OWN_SERVER, (422, "inside a private network")),
        ("no_answer", OWN_SERVER, (422, "This server did not answer.")),
        ("not_secure", OWN_SERVER, (422, "your password was not sent to it")),
        ("not_possible", OWN_SERVER, (422, "offers no way to sign in")),
    ],
)
async def test_what_the_mail_server_said_is_put_in_plain_words(
    keyed_app: RunningApp,
    servers: MailServers,
    problem: SignInProblem,
    server: dict[str, str],
    answer: tuple[int, str],
) -> None:
    status_code, said = answer
    servers.problem = problem
    async with keyed_app.signed_in_client() as (client, _):
        refused = await connect(client, **server)

    assert refused.status_code == status_code
    assert said in refused.text
    assert await sealed_password(keyed_app) is None


async def test_a_failed_change_keeps_the_mailbox_that_works(
    keyed_app: RunningApp, servers: MailServers
) -> None:
    async with keyed_app.signed_in_client() as (client, _):
        await connect(client)
        before = await sealed_password(keyed_app)
        servers.problem = "refused"
        refused = await connect(client, address="second@example.com")

    assert ADDRESS in refused.text
    assert await sealed_password(keyed_app) == before


@pytest.mark.parametrize("refused_by", ["own password", "mail server"])
async def test_attempts_are_limited(
    app_settings: Callable[..., Settings],
    database: Database,
    servers: MailServers,
    refused_by: str,
) -> None:
    servers.problem = "refused"
    wrong = {"current_password": WRONG_PASSWORD} if refused_by == "own password" else {}
    settings = app_settings(encryption_keys=(KEY,), password_change_max_attempts=2)
    async with running_app(settings) as app, app.signed_in_client() as (client, _):
        tried = [(await connect(client, **wrong)).status_code for _ in range(2)]
        asked_before = len(servers.asked)
        limited = await connect(client)

    assert tried == [422, 422]
    assert limited.status_code == 429
    assert int(limited.headers["retry-after"]) > 0
    assert "Too many attempts." in limited.text
    assert len(servers.asked) == asked_before


async def test_a_password_that_cannot_be_checked_connects_nothing(
    keyed_app: RunningApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def busy(*_: object) -> None:
        raise PasswordHashingUnavailableError

    async with keyed_app.signed_in_client() as (client, _):
        with monkeypatch.context() as patched:
            patched.setattr(keyed_app.context.accounts, "check_own_password", busy)
            refused = await connect(client)
        await connect(client)
        untouched = await client.get(PATH)
        with monkeypatch.context() as patched:
            patched.setattr(keyed_app.context.accounts, "check_own_password", busy)
            other_refused = await connect(client, address="second@example.com")

    assert refused.status_code == other_refused.status_code == 503
    assert "Your mailbox was not connected. Try again in a moment." in refused.text
    assert not another_is_open(untouched.text)
    assert another_is_open(other_refused.text)
    assert "second@example.com" in other_refused.text


async def test_signing_out_while_the_mail_server_answers_connects_nothing(
    keyed_app: RunningApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with keyed_app.signed_in_client() as (client, token):

        async def sign_out_first(*_: object) -> None:
            await client.post("/logout", data={"csrf_token": token})

        monkeypatch.setattr(PersonalMail, "check_sign_in", sign_out_first)
        ended = await connect(client)

    assert ended.status_code == 303
    assert ended.headers["location"].startswith("/login")
    assert await sealed_password(keyed_app) is None


async def test_without_a_key_the_page_says_what_is_missing(
    app: RunningApp, servers: MailServers
) -> None:
    async with app.signed_in_client() as (client, token):
        page = await client.get(PATH)
        fields = {"address": ADDRESS, "app_password": APP_PASSWORD, "current_password": PASSWORD}
        posted = await client.post(PATH, data=fields | {"csrf_token": token})

    assert "ENCRYPTION_KEYS" in page.text
    assert 'name="app_password"' not in page.text
    assert posted.status_code == 200
    assert servers.asked == []
    assert await sealed_password(app) is None


async def test_a_changed_key_is_said_and_the_mailbox_connects_again(
    app_settings: Callable[..., Settings], database: Database
) -> None:
    unreadable = "can no longer be read"
    async with (
        running_app(app_settings(encryption_keys=(KEY,))) as app,
        app.signed_in_client() as (client, _),
    ):
        await connect(client)
        assert unreadable not in (await client.get(PATH)).text
    async with (
        running_app(app_settings(encryption_keys=(OTHER_KEY, KEY))) as app,
        app.signed_in_client() as (client, _),
    ):
        assert unreadable not in (await client.get(PATH)).text
    async with (
        running_app(app_settings(encryption_keys=(OTHER_KEY,))) as app,
        app.signed_in_client() as (client, _),
    ):
        lost = await client.get(PATH)
        await connect(client)
        again = await client.get(PATH)

    assert unreadable in lost.text
    assert unreadable not in again.text


async def test_settings_lead_to_the_mailbox(keyed_app: RunningApp) -> None:
    async with keyed_app.signed_in_client() as (client, _):
        settings = await client.get("/settings")

    assert f'href="{PATH}"' in settings.text


async def test_a_mailbox_is_connected_with_the_keyboard(
    chromium: Browser, keyed_app: RunningApp
) -> None:
    await keyed_app.complete_setup()
    page = await open_signed_in(chromium, keyed_app, PATH)
    for label, typed in (
        ("Email address of the mailbox", ADDRESS),
        ("App password", APP_PASSWORD),
        ("Your Applywell password", PASSWORD),
    ):
        field = page.get_by_label(label, exact=True)
        await tab_to(page, field)
        await field.press("ControlOrMeta+a")
        await page.keyboard.type(typed)
    await page.keyboard.press("Enter")

    await expect(page.get_by_text("Your mailbox is connected.")).to_be_in_viewport()
    await page.close()


@pytest.mark.parametrize("scripts", [True, False])
async def test_a_refused_app_password_has_the_focus(
    chromium: Browser, keyed_app: RunningApp, servers: MailServers, scripts: bool
) -> None:
    servers.problem = "refused"
    await keyed_app.complete_setup()
    page = await open_signed_in(chromium, keyed_app, PATH, scripts=scripts)
    await page.get_by_label("App password", exact=True).fill(APP_PASSWORD)
    await page.get_by_label("Your Applywell password", exact=True).fill(PASSWORD)
    await press(page, "Connect mailbox")

    field = page.get_by_label("App password", exact=True)
    await expect(field).to_be_focused()
    await expect(field).to_be_in_viewport()
    await page.close()


async def test_the_page_fits_every_width_also_with_text_twice_as_large(
    chromium: Browser, keyed_app: RunningApp
) -> None:
    await keyed_app.complete_setup()
    async with keyed_app.signed_in_client() as (client, _):
        await connect(client, address=f"{'long.name.' * 6}@{'mail.' * 10}example.com")
    page = await open_signed_in(chromium, keyed_app, PATH)
    await press(page, "Connect mailbox")
    for text_size in ("100%", "200%"):
        for width in (320, 768, 1440):
            await page.set_viewport_size({"width": width, "height": 900})
            await page.evaluate("size => document.documentElement.style.fontSize = size", text_size)
            assert await page.evaluate(SIDEWAYS) == 0, (text_size, width)
            assert await page.evaluate(SMALL_TARGETS) == [], (text_size, width)
            assert await page.evaluate(OVERLAPPING_TARGETS) == [], (text_size, width)
    await page.close()
