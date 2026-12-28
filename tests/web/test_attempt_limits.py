import base64
import logging
import unicodedata
from collections.abc import Callable, Mapping
from types import MappingProxyType

import pytest
from argon2.exceptions import HashingError, VerificationError
from sqlalchemy import func, select

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.models import AccountRecord
from applywell.services.rate_limit import Attempt, AttemptLimits, AttemptLimitsUnavailableError
from applywell.web.cookies import DEVICE_COOKIE
from tests.hashing import watch_hashing
from tests.web.conftest import (
    EMAIL,
    PASSWORD,
    RunningApp,
    csrf_token,
    running_app,
    submit,
    submit_access_form,
)
from tests.web.markup import element

WRONG_PASSWORD = "not the password"
ELSEWHERE = "127.0.0.2"
OTHER_EMAIL = "other@example.com"


async def guess(
    app: RunningApp, times: int, email: str = EMAIL, address: str = "127.0.0.1"
) -> None:
    for _ in range(times):
        response = await submit(app, email=email, password=WRONG_PASSWORD, address=address)
        assert response.status_code == 422


async def status_of_a_guess(app: RunningApp, email: str = EMAIL) -> int:
    return (await submit(app, email=email, password=WRONG_PASSWORD)).status_code


async def status_of_a_sign_in(
    app: RunningApp,
    password: str = PASSWORD,
    *,
    cookies: Mapping[str, str] = MappingProxyType({}),
    forwarded_for: str | None = None,
) -> int:
    async with app.client() as client:
        client.cookies.update(dict(cookies))
        if forwarded_for:
            client.headers["X-Forwarded-For"] = forwarded_for
        page = await client.get("/login")
        response = await submit_access_form(client, csrf_token(page.text), password=password)
    return response.status_code


@pytest.fixture
def strict(app_settings: Callable[..., Settings]) -> Settings:
    return app_settings(login_max_attempts=3, login_account_max_attempts=5)


async def test_the_limit_holds_across_processes_and_restarts(
    strict: Settings, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running_app(strict) as first, running_app(strict) as second:
        await first.create_account()
        await guess(first, 2)
        await guess(second, 1)
        refused_by_the_first = await status_of_a_guess(first)
    work: list[str] = []
    async with running_app(strict) as restarted:
        watch_hashing(monkeypatch, work.append)
        refused = await submit(restarted)

    assert refused_by_the_first == 429
    assert refused.status_code == 429
    assert "Too many attempts. Try again in 5 minutes." in refused.text
    assert 0 < int(refused.headers["retry-after"]) <= 300
    assert element(refused.text, "email").attributes["value"] == EMAIL
    assert work == []


async def test_no_sign_up_or_sign_in_of_another_account_clears_a_count(
    strict: Settings, database: Database
) -> None:
    async with running_app(strict) as app:
        await app.create_account()
        await guess(app, 2)
        joined = await submit(app, "/signup", OTHER_EMAIL)
        signed_in = await submit(app, email=OTHER_EMAIL)
        await guess(app, 1)
        refused = await status_of_a_guess(app)

    assert (joined.status_code, signed_in.status_code, refused) == (303, 303, 429)


async def test_a_stranger_elsewhere_does_not_lock_the_owner_out_until_the_account_limit(
    strict: Settings, database: Database
) -> None:
    async with running_app(strict) as app:
        await app.create_account()
        await guess(app, 3, address=ELSEWHERE)
        stranger = await submit(app, password=WRONG_PASSWORD, address=ELSEWHERE)
        owner = await submit(app)
        await guess(app, 2)
        owner_after_the_account_limit = await submit(app)

    assert stranger.status_code == 429
    assert owner.status_code == 303
    assert owner_after_the_account_limit.status_code == 429


async def test_a_browser_that_signed_in_before_is_not_locked_out_by_strangers(
    strict: Settings, database: Database
) -> None:
    async with running_app(strict) as app:
        await app.create_account()
        await app.create_account(OTHER_EMAIL)
        own = (await submit(app)).cookies[DEVICE_COOKIE]
        of_another_account = (await submit(app, email=OTHER_EMAIL)).cookies[DEVICE_COOKIE]
        await guess(app, 3, address=ELSEWHERE)
        await guess(app, 2, address="127.0.0.3")
        statuses = [
            await status_of_a_sign_in(app, cookies={DEVICE_COOKIE: mark})
            for mark in (of_another_account, own + "x", own)
        ]

    assert statuses == [429, 429, 303]
    assert EMAIL not in own


@pytest.mark.parametrize(
    ("proxies", "refused_elsewhere"),
    [("127.0.0.0/8", False), ("", True), ("10.0.0.0/8", True)],
    ids=["own-proxy", "none", "another"],
)
async def test_only_an_own_proxy_is_believed_about_where_a_visitor_is(
    monkeypatch: pytest.MonkeyPatch, database: Database, proxies: str, refused_elsewhere: bool
) -> None:
    monkeypatch.setenv("TRUSTED_PROXIES", proxies)
    monkeypatch.setenv("LOGIN_MAX_ATTEMPTS", "1")
    async with running_app(Settings()) as app:
        await app.create_account()
        guessed = await status_of_a_sign_in(app, WRONG_PASSWORD, forwarded_for="192.0.2.1")
        again = await status_of_a_sign_in(app, forwarded_for="192.0.2.1")
        elsewhere = await status_of_a_sign_in(app, forwarded_for="198.51.100.7")

    assert (guessed, again) == (422, 429)
    assert elsewhere == (429 if refused_elsewhere else 303)


@pytest.mark.parametrize("email", [EMAIL, "nobody@example.com"], ids=["known", "unknown"])
async def test_known_and_unknown_accounts_are_limited_alike(
    strict: Settings, database: Database, email: str
) -> None:
    async with running_app(strict) as app:
        await app.create_account()
        statuses = [await status_of_a_guess(app, email) for _ in range(4)]

    assert statuses == [422, 422, 422, 429]


@pytest.mark.parametrize(
    ("account", "spelling"),
    [
        (EMAIL, "  PERSON@Example.COM "),
        ("jörg@example.com", unicodedata.normalize("NFD", "JÖRG@example.com")),
        ("kim@example.com", "K\u0130M@example.com"),
    ],
    ids=["capitals-and-spaces", "decomposed", "dotted-capital-i"],
)
async def test_every_spelling_of_an_address_is_one_count(
    strict: Settings, database: Database, account: str, spelling: str
) -> None:
    async with running_app(strict) as app:
        await app.create_account(account)
        await guess(app, 3, account)
        refused = await status_of_a_guess(app, spelling)

    assert refused == 429


async def test_mistakes_before_a_success_are_forgotten(
    strict: Settings, database: Database
) -> None:
    async with running_app(strict) as app:
        await app.create_account()
        await guess(app, 2)
        signed_in = await submit(app)
        await guess(app, 3)

    assert signed_in.status_code == 303


async def test_a_form_with_something_missing_is_not_counted(
    app_settings: Callable[..., Settings], database: Database
) -> None:
    async with running_app(app_settings(login_max_attempts=1)) as app:
        await app.create_account()
        missing = [
            (await submit(app, email=email, password=password)).status_code
            for email, password in ((EMAIL, ""), ("  ", PASSWORD), (EMAIL, ""))
        ]
        signed_in = await submit(app)

    assert missing == [422, 422, 422]
    assert signed_in.status_code == 303


@pytest.mark.parametrize("email", [EMAIL, "nobody@example.com"], ids=["known", "unknown"])
async def test_a_password_that_was_not_checked_is_not_counted(
    app_settings: Callable[..., Settings],
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    email: str,
) -> None:
    def out_of_memory(work: str) -> None:
        if work == "hash":
            raise HashingError("Memory allocation error")
        raise VerificationError("Memory allocation error")

    one_each = app_settings(
        login_max_attempts=1, login_account_max_attempts=1, login_address_max_attempts=1
    )
    async with running_app(one_each) as app:
        await app.create_account()
        with monkeypatch.context() as hashing_away:
            watch_hashing(hashing_away, out_of_memory)
            unchecked = [await status_of_a_guess(app, email) for _ in range(3)]
        checked = [await status_of_a_guess(app, email) for _ in range(2)]

    assert unchecked == [503, 503, 503]
    assert checked == [422, 429]


@pytest.mark.parametrize(
    "attempt", [("/login", EMAIL), ("/signup", OTHER_EMAIL)], ids=["sign-in", "sign-up"]
)
async def test_without_the_broker_nobody_gets_in_uncounted(
    app_settings: Callable[..., Settings],
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    attempt: tuple[str, str],
) -> None:
    path, email = attempt
    async with running_app(app_settings(redis_port=1, sign_up="open")) as app:
        await app.create_account()
        work: list[str] = []
        watch_hashing(monkeypatch, work.append)
        caplog.clear()
        with caplog.at_level(logging.DEBUG):
            response = await submit(app, path, email)

    assert response.status_code == 503
    assert "Try again in a moment." in response.text
    assert element(response.text, "email").attributes["value"] == email
    assert "applywell_session" not in response.headers.get("set-cookie", "")
    assert work == []
    async with database.unit_of_work() as session:
        assert await session.scalar(select(func.count(AccountRecord.id))) == 1
    [warning] = [record for record in caplog.records if record.levelno >= logging.WARNING]
    assert warning.exc_info is None
    for private in (email, PASSWORD, "127.0.0.1"):
        assert private not in warning.getMessage()


async def test_people_signed_in_are_not_affected_when_the_broker_is_away(
    app_settings: Callable[..., Settings], settings: Settings, database: Database
) -> None:
    async with running_app(app_settings(redis_port=1)) as app, app.client() as client:
        signed_in = await app.new_session()
        client.cookies.set("applywell_session", signed_in.token.get_secret_value())
        response = await client.get("/")

    assert response.status_code == 200


async def test_a_count_that_cannot_be_cleared_does_not_undo_a_sign_in(
    app: RunningApp, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def unreachable(_: AttemptLimits, __: Attempt) -> None:
        raise AttemptLimitsUnavailableError("ConnectionError")

    await app.create_account()
    monkeypatch.setattr(AttemptLimits, "forgive", unreachable)

    response = await submit(app)

    assert response.status_code == 303
    assert "A successful sign-in stays counted (ConnectionError)" in caplog.text


async def request_a_websocket(app: RunningApp, address: str) -> str:
    async with app.client(address) as client:
        response = await client.get(
            "/events",
            headers={
                "Connection": "Upgrade",
                "Upgrade": "websocket",
                "Sec-WebSocket-Version": "13",
                "Sec-WebSocket-Key": base64.b64encode(b"the sample nonce").decode(),
            },
        )
    return f"{response.status_code} {response.headers['location']}"


async def test_an_attempt_that_cannot_be_withdrawn_is_still_answered_as_busy(
    app: RunningApp, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def unreachable(_: AttemptLimits, __: Attempt) -> None:
        raise AttemptLimitsUnavailableError("ConnectionError")

    def out_of_memory(_: str) -> None:
        raise VerificationError("Memory allocation error")

    await app.create_account()
    monkeypatch.setattr(AttemptLimits, "withdraw", unreachable)
    watch_hashing(monkeypatch, out_of_memory)
    caplog.clear()

    response = await submit(app)

    assert response.status_code == 503
    assert "Try again in a moment." in response.text
    assert element(response.text, "email").attributes["value"] == EMAIL
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == [
        "Sign-in failed: a password could not be checked",
        "An unchecked sign-in stays counted (ConnectionError)",
    ]


async def test_no_address_of_a_client_or_an_account_reaches_the_logs(
    app: RunningApp, caplog: pytest.LogCaptureFixture
) -> None:
    await app.create_account()

    with caplog.at_level(logging.DEBUG):
        await submit(app, password=WRONG_PASSWORD, address=ELSEWHERE)
        upgrade = await request_a_websocket(app, ELSEWHERE)

    assert upgrade == "303 /login"
    # The HTTP client of this test logs its own address, which no server does.
    served = [
        record.getMessage()
        for record in caplog.records
        if not record.name.startswith(("httpx", "httpcore"))
    ]
    assert '- - "POST /login HTTP/1.1" 422' in served
    for private in (EMAIL, ELSEWHERE):
        assert not [message for message in served if private in message]
