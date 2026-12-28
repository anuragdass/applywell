"""Stands between a page and the employer: an application passes once, when it is let through."""

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlsplit

from playwright.async_api import Page, Request, Route

_READS: Final = frozenset({"GET", "HEAD", "OPTIONS"})


async def keep_back(route: Route) -> None:
    # Any other failure of a form that is sent as a page replaces the page with an error.
    await route.abort("aborted")


@dataclass(frozen=True, slots=True)
class SiteTraffic:
    """How the requests of a site are told apart."""

    servers: str
    is_an_application: Callable[[Request], bool]
    is_an_upload: Callable[[Request], bool]
    """What the page sends to those servers while it is filled in."""

    def sends_an_application(self, request: Request) -> bool:
        return request.method not in _READS and self.is_an_application(request)


class SubmissionGate:
    def __init__(self, page: Page, traffic: SiteTraffic) -> None:
        self._context = page.context
        self._traffic = traffic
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
        elif self._traffic.sends_an_application(request):
            if self._expected is None or self._expected.done():
                await keep_back(route)
            else:
                self._expected.set_result(route)
        # An application in a form that is not known here must not slip through either.
        elif self._expected is not None and self._goes_to_the_employer(request):
            await keep_back(route)
        else:
            await route.fallback()

    def _goes_to_the_employer(self, request: Request) -> bool:
        servers = self._traffic.servers
        host = urlsplit(request.url).hostname or ""
        is_theirs = host == servers or host.endswith(f".{servers}")
        return is_theirs and not self._traffic.is_an_upload(request)
