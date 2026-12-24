import asyncio
import re
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx2
import pytest
from pydantic import SecretStr

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.schemas.accounts import Credentials, SignedIn
from applywell.web.context import AppContext
from applywell.web.server import LiveAwareServer
from tests.conftest import eventually

EMAIL = "person@example.com"
PASSWORD = "plum orbit seventeen lanterns"
CREDENTIALS = Credentials(email=EMAIL, password=SecretStr(PASSWORD))
CSRF_FIELD = re.compile(r'name="csrf_token" value="([^"]+)"')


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

    def client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(base_url=self.url, headers={"Origin": self.url}, timeout=10)

    async def create_account(self) -> None:
        if await self.context.accounts.sign_up_open():
            await self.context.accounts.register(CREDENTIALS)

    async def new_session(self) -> SignedIn:
        await self.create_account()
        return await self.context.accounts.authenticate(CREDENTIALS)

    @asynccontextmanager
    async def signed_in_client(self) -> AsyncGenerator[tuple[httpx2.AsyncClient, str]]:
        await self.create_account()
        async with self.client() as client:
            token = csrf_token((await client.get("/login")).text)
            response = await submit_access_form(client, token)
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


@pytest.fixture
def app_settings(settings: Settings) -> Callable[..., Settings]:
    def with_overrides(**overrides: object) -> Settings:
        return settings.model_copy(update=overrides)

    return with_overrides


@pytest.fixture
def production_settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("DEBUG", "false")
    monkeypatch.setenv("ALLOWED_HOSTS", "127.0.0.1")
    monkeypatch.delenv("SESSION_COOKIE_SECURE", raising=False)
    return Settings()


@pytest.fixture
async def app(settings: Settings, database: Database) -> AsyncGenerator[RunningApp]:
    async with running_app(settings) as running:
        yield running
