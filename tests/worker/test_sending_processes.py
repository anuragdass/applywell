import asyncio
import os
import signal
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from celery import Celery
from playwright.async_api import async_playwright
from redis import Redis

from applywell.clients.live_channel import LiveChannel
from applywell.clients.redis_client import create_redis
from applywell.config import Settings
from applywell.db.connection import Database
from applywell.schemas.applications import WantedJob
from applywell.schemas.live_view import HandMoves, PageFrame
from applywell.services.applications import withdraw_approval
from applywell.worker.queues import BROWSER_QUEUE, SEND_APPLICATION_TASK
from tests.browser_remote import free_port, launch
from tests.conftest import eventually
from tests.db.test_submissions import approve_as_shown, only
from tests.practice_form import OFFLINE
from tests.services.test_application_sending import (
    approved,
    employer,
    tools,
)
from tests.services.test_attended_sending import SEND
from tests.worker.employer_signals import (
    ARRIVED,
    BREAKS,
    NEVER_ANSWERS,
    PRIVATE_WORDS,
    WORKER,
)
from tests.worker.test_browser_processes import browser_worker, logged
from tests.worker.test_skill_matching_processes import SHORT, stack

__all__ = ["approved", "employer", "tools"]

pytestmark = [pytest.mark.timeout(120), pytest.mark.usefixtures("approved")]

EMPLOYER = "tests.worker.practice_employer"
LIMITS = SHORT | {
    "SUBMISSION_SWEEP_INTERVAL_SECONDS": "1",
    "SUBMISSION_RETRY_SECONDS": "1",
    "BROWSER_CONNECT_TIMEOUT_SECONDS": "2",
    "BROWSER_SESSION_SECONDS": "12",
    "BROWSER_TASK_DEADLINE_SECONDS": "19",
    "BROWSER_TASK_SOFT_TIME_LIMIT_SECONDS": "20",
    "BROWSER_TASK_TIME_LIMIT_SECONDS": "21",
    "SUBMISSION_LEASE_SECONDS": "22",
    "APPLICATION_PAGE_STEP_SECONDS": "1",
    "APPLICATION_PAGE_LOAD_SECONDS": "2",
    "LIVE_VIEW_ABSENCE_SECONDS": "3",
    "LIVE_VIEW_QUIET_SECONDS": "1",
}


@dataclass(frozen=True)
class Workers:
    celery_app: Celery
    folder: Path
    port: int

    @property
    def log(self) -> Path:
        return self.folder / "browser.log"

    @asynccontextmanager
    async def running(self) -> AsyncGenerator[None]:
        async with (
            stack(self.celery_app, self.folder, limits=LIMITS),
            browser_worker(self.celery_app, self.log, self.port, EMPLOYER, **LIMITS),
        ):
            yield


@pytest.fixture
async def workers(celery_app: Celery, tmp_path: Path) -> AsyncGenerator[Workers]:
    port = free_port()
    async with async_playwright() as playwright:
        browser = await launch(playwright, port, *OFFLINE)
        yield Workers(celery_app, tmp_path, port)
        await browser.close()


async def ends_as(database: Database, state: str) -> None:
    async def reached() -> bool:
        return (await only(database)).state == state

    await eventually(reached, 60)


def test_the_practice_employer_replaces_nothing_in_the_test_process() -> None:
    assert EMPLOYER not in sys.modules


async def test_an_approved_application_is_sent_once_from_the_approval_on(
    database: Database, broker: Redis, workers: Workers
) -> None:
    async with workers.running():
        await ends_as(database, "sent")
        submission_id = str((await only(database)).id)
        for _ in range(3):
            workers.celery_app.send_task(
                SEND_APPLICATION_TASK, (submission_id,), queue=BROWSER_QUEUE
            )
        await logged(workers.log, rf"{SEND_APPLICATION_TASK}\[.*succeeded", times=4)

    assert broker.get(ARRIVED) == "1"


async def test_a_worker_killed_while_sending_leaves_it_unconfirmed_and_never_sends_again(
    database: Database, broker: Redis, workers: Workers
) -> None:
    broker.set(NEVER_ANSWERS, "yes")

    async with workers.running():

        async def arrived() -> bool:
            return broker.get(ARRIVED) is not None

        await eventually(arrived, 40)
        os.kill(int(str(broker.get(WORKER))), signal.SIGKILL)
        broker.delete(NEVER_ANSWERS)
        await ends_as(database, "unconfirmed")
        # Long enough for the message of the killed task to come back and for further sweeps.
        await asyncio.sleep(3)

    assert (await only(database)).state == "unconfirmed"
    assert broker.get(ARRIVED) == "1"


async def test_the_person_sends_it_themselves_through_the_worker(
    database: Database, broker: Redis, workers: Workers, approved: WantedJob
) -> None:
    assert await withdraw_approval(approved, database=database)
    assert await approve_as_shown(database, approved, attended=True)
    record = await only(database)
    async with create_redis(Settings(), "applywell-tests") as redis, workers.running():
        channel = LiveChannel(redis, record.id)
        async with channel.view() as view, asyncio.timeout(60):
            async for message in view:
                if isinstance(message, PageFrame):
                    break
            assert (await only(database)).state == "approved"
            assert await channel.act(HandMoves(moves=SEND))
            await ends_as(database, "sent")

    assert broker.get(ARRIVED) == "1"


async def test_a_page_that_always_breaks_is_given_up_without_a_word_of_what_was_typed(
    database: Database, broker: Redis, workers: Workers
) -> None:
    broker.set(BREAKS, "yes")

    async with workers.running():
        await ends_as(database, "stopped")

    assert (await only(database)).stop == {"reason": "page_failed", "problems": []}
    assert (
        workers.log.read_text().count("broke off (KeyError)") == Settings().submission_max_attempts
    )
    assert PRIVATE_WORDS not in workers.log.read_text()


async def test_without_a_browser_it_waits_and_no_attempt_is_counted(
    database: Database, broker: Redis, workers: Workers
) -> None:
    workers = replace(workers, port=free_port())

    async with workers.running():
        await logged(workers.log, "waits, the browser cannot be used", times=2)

    record = await only(database)
    assert record.state == "approved"
    assert record.unfinished_claims <= 1
    assert broker.get(ARRIVED) is None
