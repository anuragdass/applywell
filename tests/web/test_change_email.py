import logging
from collections.abc import AsyncGenerator

import httpx2
import pytest
from sqlalchemy import select

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.models import EventRecord
from applywell.services.passwords import PasswordHashingUnavailableError
from tests.account_mail import Mailroom, link_token, open_mailroom, words
from tests.web.conftest import (
    EMAIL,
    PASSWORD,
    RunningApp,
    csrf_token,
    running_app,
    submit,
)
from tests.web.markup import element

NEW_EMAIL = "new.address@example.com"
OTHER_EMAIL = "other@example.com"
THIRD_EMAIL = "third@example.com"
WRONG_PASSWORD = "not the password"
ENDED = "This link no longer works"


@pytest.fixture
async def mailroom(database: Database, settings: Settings) -> AsyncGenerator[Mailroom]:
    async with open_mailroom(database, settings) as opened:
        yield opened


async def ask(
    client: httpx2.AsyncClient, new_email: str = NEW_EMAIL, password: str = PASSWORD
) -> httpx2.Response:
    page = await client.get("/settings/email")
    fields = {"new_email": new_email, "current_password": password}
    token = {"csrf_token": csrf_token(page.text)}
    return await client.post("/settings/email", data=fields | token)


async def confirm(
    client: httpx2.AsyncClient, link: str, password: str = PASSWORD
) -> httpx2.Response:
    page = await client.get(link)
    return await client.post(link, data={"password": password, "csrf_token": csrf_token(page.text)})


async def ask_by_mail(app: RunningApp, mailroom: Mailroom, new_email: str = NEW_EMAIL) -> str:
    async with app.signed_in_client() as (client, _):
        assert (await ask(client, new_email)).status_code == 303
    message = await mailroom.deliver_one()
    assert message["To"] == new_email
    return f"/confirm-new-email?link={link_token(message)}"


async def can_sign_in(app: RunningApp, email: str) -> bool:
    return (await submit(app, email=email)).status_code == 303


async def events(database: Database) -> list[str]:
    async with database.unit_of_work() as session:
        return list(await session.scalars(select(EventRecord.kind)))


async def test_on_a_persons_own_computer_the_address_changes_at_once(
    app: RunningApp, database: Database
) -> None:
    async with app.signed_in_client() as (client, _):
        changed = await ask(client, " New.Address@Example.com ")
        settings = await client.get(changed.headers["location"])

    assert (changed.status_code, changed.headers["location"]) == (303, "/settings?done=email")
    assert "Your email address is changed." in settings.text
    assert NEW_EMAIL in settings.text
    assert await can_sign_in(app, NEW_EMAIL)
    assert not await can_sign_in(app, EMAIL)
    assert await events(database) == ["profile_changed"]


async def test_a_confirmed_address_changes_only_by_the_link_and_the_password(
    confirming_app: RunningApp, mailroom: Mailroom, database: Database
) -> None:
    app = confirming_app
    async with app.signed_in_client() as (client, _):
        asked = await ask(client)
        told = await client.get(asked.headers["location"])
    link = f"/confirm-new-email?link={link_token(await mailroom.deliver_one())}"
    async with app.client() as client:
        opened = await client.get(link)
        wrong = await confirm(client, link, WRONG_PASSWORD)
        before = await can_sign_in(app, EMAIL), await can_sign_in(app, NEW_EMAIL)
        confirmed = await confirm(client, link)
        overview = await client.get("/setup", follow_redirects=True)
        used = await client.get(link)

    assert "Check your new mailbox" in told.text
    assert element(opened.text, "email").attributes["value"] == NEW_EMAIL
    assert (wrong.status_code, before) == (422, (True, False))
    assert "That is not the password of your account." in wrong.text
    assert (confirmed.status_code, confirmed.headers["location"]) == (303, "/setup")
    assert "Sign out" in overview.text
    assert ENDED in used.text
    assert await can_sign_in(app, NEW_EMAIL)
    assert not await can_sign_in(app, EMAIL)
    notice = await mailroom.deliver_one()
    assert notice["To"] == EMAIL
    assert "has a new email address" in words(notice)
    assert await events(database) == ["profile_changed"]


async def test_whoever_reads_the_former_address_gets_in_by_no_older_link(
    confirming_app: RunningApp, mailroom: Mailroom
) -> None:
    async with confirming_app.client() as client:
        await confirming_app.create_account()
        page = await client.get("/forgot-password")
        await client.post(
            "/forgot-password", data={"email": EMAIL, "csrf_token": csrf_token(page.text)}
        )
        reset = link_token(await mailroom.deliver_one())
        link = await ask_by_mail(confirming_app, mailroom)
        await confirm(client, link)
        opened = await client.get(f"/reset-password?link={reset}")

    assert ENDED in opened.text


async def test_only_the_address_asked_for_last_can_be_confirmed(
    confirming_app: RunningApp, mailroom: Mailroom
) -> None:
    first = await ask_by_mail(confirming_app, mailroom)
    second = await ask_by_mail(confirming_app, mailroom, OTHER_EMAIL)
    async with confirming_app.signed_in_client() as (client, _):
        for new_email in (NEW_EMAIL, THIRD_EMAIL):
            await ask(client, new_email)
        [arrived] = await mailroom.deliver()
        ended = [ENDED in (await client.get(link)).text for link in (first, second)]

    assert arrived["To"] == THIRD_EMAIL
    assert ended == [True, True]


async def test_only_an_email_says_that_an_address_is_taken(
    confirming_app: RunningApp, mailroom: Mailroom
) -> None:
    await confirming_app.create_account(OTHER_EMAIL)
    async with confirming_app.signed_in_client() as (client, _):
        taken = await ask(client, OTHER_EMAIL)

    message = await mailroom.deliver_one()
    assert taken.headers["location"] == "/settings/email?sent=1"
    assert message["To"] == OTHER_EMAIL
    assert "It already has one." in words(message)


async def test_an_address_taken_after_the_email_went_out_is_not_given_twice(
    confirming_app: RunningApp, mailroom: Mailroom
) -> None:
    link = await ask_by_mail(confirming_app, mailroom)
    await confirming_app.create_account(NEW_EMAIL)
    async with confirming_app.client() as client:
        refused = await confirm(client, link)

    assert refused.status_code == 409
    assert ENDED in refused.text
    assert await can_sign_in(confirming_app, EMAIL)


@pytest.mark.parametrize(
    ("new_email", "password", "said"),
    [
        ("", PASSWORD, "Enter your new email address."),
        ("no-at-sign", PASSWORD, "Enter a full email address"),
        (NEW_EMAIL, "", "Enter your current password."),
        (NEW_EMAIL, WRONG_PASSWORD, "That is not your current password."),
        (EMAIL.upper(), PASSWORD, "This is your email address now."),
        (OTHER_EMAIL, PASSWORD, "Another account already uses this email address."),
    ],
    ids=["missing", "shapeless", "no-password", "wrong-password", "same", "taken"],
)
async def test_what_is_wrong_is_said_and_what_was_typed_is_kept(
    app: RunningApp, new_email: str, password: str, said: str
) -> None:
    await app.create_account(OTHER_EMAIL)
    async with app.signed_in_client() as (client, _):
        refused = await ask(client, new_email, password)

    assert refused.status_code == 422
    assert said in refused.text
    assert element(refused.text, "new_email").attributes.get("value", "") == new_email
    assert "value" not in element(refused.text, "current_password").attributes
    assert await can_sign_in(app, EMAIL)


async def test_wrong_passwords_are_limited_and_asking_does_not_clear_the_count(
    confirming_settings: Settings, database: Database
) -> None:
    limits = {"password_change_max_attempts": 2, "account_email_max_requests": 3}
    async with (
        running_app(confirming_settings.model_copy(update=limits)) as app,
        app.signed_in_client() as (client, _),
    ):
        wrong = [(await ask(client, NEW_EMAIL, WRONG_PASSWORD)).status_code for _ in range(2)]
        limited = await ask(client)
        no_more_emails = await ask(client)
        still_limited = await ask(client, OTHER_EMAIL)

    assert wrong == [422, 422]
    for refused in (limited, no_more_emails, still_limited):
        assert refused.status_code == 429
        assert int(refused.headers["retry-after"]) > 0
    assert element(limited.text, "current_password").attributes["aria-invalid"] == "true"
    assert element(no_more_emails.text, "new_email").attributes["aria-invalid"] == "true"
    assert element(still_limited.text, "current_password").attributes["aria-invalid"] == "true"


async def test_a_password_that_cannot_be_checked_changes_nothing(
    app: RunningApp, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def busy(*_: object) -> None:
        raise PasswordHashingUnavailableError

    async with app.signed_in_client() as (client, _):
        with monkeypatch.context() as patched, caplog.at_level(logging.INFO):
            patched.setattr(app.context.accounts, "check_own_password", busy)
            refused = await ask(client)

    assert refused.status_code == 503
    assert "Your email address was not changed. Try again in a moment." in refused.text
    assert NEW_EMAIL not in caplog.text
    assert await can_sign_in(app, EMAIL)


async def test_an_unknown_link_offers_the_way_to_a_new_one(confirming_app: RunningApp) -> None:
    async with confirming_app.client() as client:
        opened = await client.get("/confirm-new-email?link=unknown")

    assert ENDED in opened.text
    assert 'href="/settings/email"' in opened.text


async def test_settings_lead_to_the_change(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, _):
        settings = await client.get("/settings")

    assert 'href="/settings/email"' in settings.text
    assert EMAIL in settings.text
