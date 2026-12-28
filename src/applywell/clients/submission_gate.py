"""Stands between a page and the employer: an application passes once, when it is let through."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Final
from urllib.parse import urlsplit

from playwright.async_api import Page, Request, Route
from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

_READS: Final = frozenset({"GET", "HEAD", "OPTIONS"})
_EMPLOYERS_SERVERS: Final = "greenhouse.io"


class _SentApplication(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    job_application: dict[str, JsonValue]


class SubmissionGate:
    def __init__(self, page: Page) -> None:
        self._context = page.context
        self._expected: asyncio.Future[Route] | None = None

    async def close(self) -> None:
        await self._context.route("**/*", self._judge)

    @asynccontextmanager
    async def expecting(self) -> AsyncGenerator[asyncio.Future[Route]]:
        """The one application that arrives at the gate meanwhile is held until it is decided on."""
        self._expected = asyncio.get_running_loop().create_future()
        try:
            yield self._expected
        finally:
            self._expected.cancel()
            self._expected = None

    async def _judge(self, route: Route) -> None:
        request = route.request
        if request.method in _READS:
            await route.fallback()
        elif _is_an_application(request):
            if self._expected is None or self._expected.done():
                await route.abort()
            else:
                self._expected.set_result(route)
        # An application in a form that is not known here must not slip through either.
        elif self._expected is not None and _goes_to_the_employer(request):
            await route.abort()
        else:
            await route.fallback()


def _is_an_application(request: Request) -> bool:
    try:
        _SentApplication.model_validate_json(request.post_data_buffer or b"")
    except ValidationError:
        return False
    return True


def _goes_to_the_employer(request: Request) -> bool:
    host = urlsplit(request.url).hostname or ""
    return host == _EMPLOYERS_SERVERS or host.endswith(f".{_EMPLOYERS_SERVERS}")
