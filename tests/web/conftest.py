import asyncio
import re
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx2
import pytest
from argon2 import PasswordHasher, profiles
from playwright.async_api import Browser, BrowserContext, Page, Playwright
from pydantic import SecretStr

from applywell.config import Settings
from applywell.db.accounts import confirm_address, find_password_account
from applywell.db.connection import Database
from applywell.schemas.accounts import AccountEmail, Credentials, SignedIn
from applywell.schemas.profile import (
    JOB_PREFERENCES_KIND,
    RESUME_QUESTION,
    Basics,
    FullName,
    Markets,
    Phone,
    Residence,
)
from applywell.services import passwords
from applywell.services.passwords import hash_password
from applywell.services.profile import save_basics, skip_questions
from applywell.web.context import AppContext
from applywell.web.server import LiveAwareServer
from tests.conftest import add_account, eventually
from tests.web.markup import (
    assert_a_file_can_be_sent,
    assert_a_missing_answer_can_be_shown,
    assert_forms_can_be_told_apart,
    assert_ids_are_distinct,
)

EMAIL = "person@example.com"
PASSWORD = "plum orbit seventeen lanterns"
CREDENTIALS = Credentials(email=EMAIL, password=SecretStr(PASSWORD))
CSRF_FIELD = re.compile(r'name="csrf_token" value="([^"]+)"')
BASICS = Basics(
    full_name=FullName(name="Asha Testwell"),
    residence=Residence(city="Pune", country="IN"),
    phone=Phone(number="+919876543210"),
    markets=Markets(markets=frozenset({"india"})),
)


async def check_page(response: httpx2.Response) -> None:
    if response.headers.get("content-type", "").startswith("text/html"):
        await response.aread()
        assert_forms_can_be_told_apart(response.text)
        assert_ids_are_distinct(response.text)
        assert_a_missing_answer_can_be_shown(response.text)
        # A fragment that htmx swaps in has no scripts of its own: the page around it has them.
        if "hx-request" not in response.request.headers:
            assert_a_file_can_be_sent(response.text)


def csrf_token(page: str) -> str:
    match = CSRF_FIELD.search(page)
    assert match
    return match.group(1)


async def submit_access_form(
    client: httpx2.AsyncClient,
    token: str,
    path: str = "/login",
    email: str = EMAIL,
    password: str = PASSWORD,
) -> httpx2.Response:
    return await client.post(path, data={"email": email, "password": password, "csrf_token": token})


async def submit(
    app: RunningApp,
    path: str = "/login",
    email: str = EMAIL,
    password: str = PASSWORD,
    address: str = "127.0.0.1",
) -> httpx2.Response:
    async with app.client(address) as client:
        page = await client.get(path)
        return await submit_access_form(client, csrf_token(page.text), path, email, password)


STATUS_AT_REST = """() =>
  performance.getEntriesByType("resource").some(({ name }) => name.endsWith("/agent/status"))
  && !document.querySelector(".htmx-request, .htmx-swapping, .htmx-settling")"""


async def at_rest(page: Page) -> None:
    # A button that a refresh has just drawn is pressed without the script until htmx has taken it.
    await page.wait_for_function(STATUS_AT_REST)


async def after_the_quiet_moment(page: Page) -> None:
    # A form that a swap has just put on the page takes no press for a moment, and shows no sign.
    await page.wait_for_timeout(800)


async def stop_the_clock(page: Page) -> None:
    # The page's time then moves only as a test says, however slow the machine is.
    await page.clock.install()
    await page.clock.pause_at(datetime.now(UTC) + timedelta(minutes=1))


RECORD_PRESSES_SENT = """
window.sent = [];
window.answered = false;
document.addEventListener("htmx:beforeRequest", ({ detail }) => {
  if (detail.requestConfig.verb !== "post") return;
  window.sent.push(detail.requestConfig.path);
  // htmx raises no event on the document for the answer to a form that has left the page.
  detail.xhr.addEventListener("loadend", () => { window.answered = true; });
});
"""


async def the_answer_has_arrived(page: Page) -> None:
    async def arrived() -> bool:
        return bool(await page.evaluate("window.answered"))

    await eventually(arrived)
    await page.evaluate("window.answered = false")


async def sent_from(page: Page) -> list[str]:
    sent: list[str] = await page.evaluate("window.sent")
    return sent


@dataclass(frozen=True)
class RunningApp:
    server: LiveAwareServer
    serving: asyncio.Task[None]
    port: int
    settings: Settings

    @property
    def context(self) -> AppContext:
        return self.server.context

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def client(self, address: str = "127.0.0.1") -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            base_url=self.url,
            headers={"Origin": self.url},
            timeout=10,
            transport=httpx2.AsyncHTTPTransport(local_address=address),
            event_hooks={"response": [check_page]},
        )

    async def create_account(self, email: str = EMAIL) -> UUID:
        async with self.context.database.unit_of_work() as session:
            found = await find_password_account(session, AccountEmail(email=email))
        if found:
            return found.account.id
        account_id = await self._add_account(email)
        async with self.context.database.unit_of_work() as session:
            await confirm_address(session, account_id)
        return account_id

    async def _add_account(self, email: str) -> UUID:
        credentials = Credentials(email=email, password=CREDENTIALS.password)
        if await self.context.accounts.sign_up_open():
            return (await self.context.accounts.register(credentials)).account.id
        # With first_account sign-up, any other account goes straight into the database.
        password_hash = await hash_password(credentials.password)
        return await add_account(self.context.database, email, password_hash)

    async def complete_basics(self, email: str = EMAIL) -> None:
        account_id = await self.create_account(email)
        await save_basics(account_id, BASICS, database=self.context.database)

    async def skip_resume(self, email: str = EMAIL) -> None:
        account_id = await self.create_account(email)
        await skip_questions(account_id, {RESUME_QUESTION}, database=self.context.database)

    async def complete_setup(self, email: str = EMAIL) -> None:
        await self.complete_basics(email)
        await self.skip_resume(email)
        account_id = await self.create_account(email)
        database = self.context.database
        await skip_questions(
            account_id, {"work_eligibility_india", JOB_PREFERENCES_KIND}, database=database
        )

    async def new_session(self, email: str = EMAIL) -> SignedIn:
        await self.create_account(email)
        return await self.context.accounts.authenticate(
            Credentials(email=email, password=CREDENTIALS.password)
        )

    @asynccontextmanager
    async def signed_in_client(
        self, email: str = EMAIL
    ) -> AsyncGenerator[tuple[httpx2.AsyncClient, str]]:
        await self.create_account(email)
        async with self.client() as client:
            token = csrf_token((await client.get("/login")).text)
            response = await submit_access_form(client, token, email=email)
            assert response.status_code == 303
            yield client, csrf_token((await client.get("/")).text)

    async def stop(self) -> None:
        self.server.should_exit = True
        await self.serving


@asynccontextmanager
async def running_app(
    settings: Settings, wait_for_listener: bool = True, port: int = 0
) -> AsyncGenerator[RunningApp]:
    server = LiveAwareServer(settings, host="127.0.0.1", port=port)
    serving = asyncio.create_task(server.serve())

    async def started() -> bool:
        return server.started and (
            not wait_for_listener or server.context.listener.connected.is_set()
        )

    await eventually(started)
    port = server.servers[0].sockets[0].getsockname()[1]
    app = RunningApp(server, serving, port, settings)
    try:
        yield app
    finally:
        await app.stop()


@pytest.fixture(autouse=True)
def quick_password_hashes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(passwords, "_hasher", PasswordHasher.from_parameters(profiles.CHEAPEST))


@pytest.fixture
def app_settings(settings: Settings) -> Callable[..., Settings]:
    def with_overrides(**overrides: object) -> Settings:
        return settings.model_copy(update=overrides)

    return with_overrides


@pytest.fixture
def production_settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("DEBUG", "false")
    monkeypatch.setenv("ALLOWED_HOSTS", "127.0.0.1")
    monkeypatch.setenv("PUBLIC_URL", "https://127.0.0.1")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_FROM", "jobs@example.com")
    monkeypatch.setenv("ENCRYPTION_KEYS", "an-encryption-key-for-production-tests")
    monkeypatch.delenv("SESSION_COOKIE_SECURE", raising=False)
    return Settings()


@pytest.fixture
async def app(settings: Settings, database: Database) -> AsyncGenerator[RunningApp]:
    async with running_app(settings) as running:
        yield running


@pytest.fixture
def confirming_settings(app_settings: Callable[..., Settings]) -> Settings:
    """Confirms addresses as production does, and still answers plain http."""
    return app_settings(debug=False, session_cookie_secure=False, sign_up="open")


@pytest.fixture
async def confirming_app(
    confirming_settings: Settings, database: Database
) -> AsyncGenerator[RunningApp]:
    async with running_app(confirming_settings) as running:
        yield running


@pytest.fixture
async def first_account_app(
    app_settings: Callable[..., Settings], database: Database
) -> AsyncGenerator[RunningApp]:
    async with running_app(app_settings(sign_up="first_account")) as running:
        yield running


@pytest.fixture
async def quiet_app(
    app_settings: Callable[..., Settings], database: Database
) -> AsyncGenerator[RunningApp]:
    async with running_app(app_settings(heartbeat_timeout_seconds=600)) as app:
        yield app


@pytest.fixture(scope="session")
async def launched_chromium(shared_playwright: Playwright) -> AsyncGenerator[Browser]:
    launched = await shared_playwright.chromium.launch()
    yield launched
    await launched.close()


@pytest.fixture
async def chromium(launched_chromium: Browser) -> AsyncGenerator[Browser]:
    """The same one for every test, without anything of the tests before."""
    yield launched_chromium
    for context in launched_chromium.contexts:
        await context.close()


@pytest.fixture
async def browser(chromium: Browser) -> BrowserContext:
    context = await chromium.new_context()
    context.set_default_timeout(10_000)
    return context
