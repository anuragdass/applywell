"""An employer whose feed and page answer inside the worker. What arrives there is counted."""

import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from functools import partial

import httpx2
import pytest
from playwright.async_api import BrowserContext

from applywell.clients.browser import BrowserSessions
from applywell.config import BrowserKind
from applywell.worker import runtime
from tests.practice_form import PracticeForm
from tests.services.test_application_sending import SHOWN, Employer
from tests.worker.redis_client import redis_client

ARRIVED = "employer:arrived"
NEVER_ANSWERS = "employer:never-answers"
BREAKS = "employer:page-breaks"
WORKER = "employer:pid"
PRIVATE_WORDS = "typed-into-the-form-91c4"

_open_session = BrowserSessions.session


async def _count() -> None:
    client = redis_client()
    client.set(WORKER, os.getpid())
    client.incr(ARRIVED)


@asynccontextmanager
async def _session(
    sessions: BrowserSessions, kind: BrowserKind | None = None
) -> AsyncGenerator[BrowserContext]:
    client = redis_client()
    if client.get(BREAKS):
        raise KeyError(PRIVATE_WORDS)
    practice = PracticeForm([SHOWN])
    practice.before_answering = _count
    practice.answers = not client.get(NEVER_ANSWERS)
    async with _open_session(sessions, kind) as context:
        await practice.serve(context)
        yield context


async def _open_http_client(employer: Employer) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(transport=httpx2.MockTransport(employer.answer))


_patch = pytest.MonkeyPatch()
_patch.setattr(BrowserSessions, "session", _session)
_patch.setattr(runtime, "open_http_client", partial(_open_http_client, Employer()))
