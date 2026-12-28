from collections.abc import AsyncGenerator, Callable
from pathlib import Path

import pytest
import trustme
from playwright.async_api import BrowserContext, Page, async_playwright

from applywell.config import Settings
from tests.practice_form import OFFLINE
from tests.smtp_server import trust

type Configure = Callable[..., Settings]


@pytest.fixture(scope="session")
def authority() -> trustme.CA:
    return trustme.CA()


@pytest.fixture
def configure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, authority: trustme.CA) -> Configure:
    trust(authority, tmp_path, monkeypatch)
    for name in Settings.model_fields:
        if name.startswith("smtp_"):
            monkeypatch.delenv(name.upper(), raising=False)

    def build(**variables: object) -> Settings:
        for name, value in variables.items():
            monkeypatch.setenv(f"SMTP_{name.upper()}", str(value))
        return Settings()

    return build


@pytest.fixture(scope="module")
async def context() -> AsyncGenerator[BrowserContext]:
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch(args=OFFLINE)
        yield await chromium.new_context()
        await chromium.close()


@pytest.fixture
async def page(context: BrowserContext) -> AsyncGenerator[Page]:
    opened = await context.new_page()
    yield opened
    await opened.close()
    await context.unroute_all()
