import asyncio
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import pytest
from celery import Celery
from playwright.async_api import Error, Playwright, async_playwright
from redis import Redis

from applywell.worker.queues import BROWSER_QUEUE, CHECK_BROWSER_TASK
from tests.browser_remote import Remote, drivers_in_group, free_port, launch
from tests.conftest import eventually
from tests.worker.browser_probe_tasks import PRIVATE_WORDS
from tests.worker.test_worker_processes import (
    WORKER_ENVIRONMENT,
    celery_process,
    running_worker,
)

# A worker that does not end a task shows as a wait that never ends.
pytestmark = pytest.mark.timeout(90)

NODE = "browser@probe"
ANSWERS = "The browser answers"
UNUSABLE = "The browser cannot be used"
LIMITS = {
    "BROWSER_HOST": "localhost",
    "BROWSER_CONNECT_TIMEOUT_SECONDS": "3",
}


@pytest.fixture
async def playwright() -> AsyncGenerator[Playwright]:
    async with async_playwright() as running:
        yield running


@pytest.fixture
async def remote(playwright: Playwright) -> AsyncGenerator[Remote]:
    port = free_port()
    browser = await launch(playwright, port)
    yield Remote(browser, port)
    await browser.close()


@asynccontextmanager
async def browser_worker(
    celery_app: Celery,
    log: Path,
    port: int,
    probe: str = "tests.worker.browser_probe_tasks",
    **environment: str,
) -> AsyncGenerator[asyncio.subprocess.Process]:
    async with celery_process(
        log,
        "worker",
        "--queues",
        BROWSER_QUEUE,
        "--include",
        probe,
        "--hostname",
        NODE,
        application="applywell.worker.browser_app",
        BROWSER_PORT=str(port),
        **LIMITS | environment,
    ) as process:

        async def ready() -> bool:
            return await answers_ping(celery_app)

        await eventually(ready)
        yield process


async def answers_ping(celery_app: Celery) -> bool:
    return bool(await asyncio.to_thread(celery_app.control.ping, [NODE], 0.5))


def send(celery_app: Celery, task: str, *arguments: float) -> None:
    celery_app.send_task(task, arguments, queue=BROWSER_QUEUE)


def occurrences(log: Path, pattern: str) -> int:
    return len(re.findall(pattern, log.read_text()))


async def logged(log: Path, pattern: str, times: int = 1) -> None:
    async def seen() -> bool:
        return occurrences(log, pattern) >= times

    await eventually(seen, 40)


async def holds(remote: Remote, sessions: int) -> None:
    async def open_sessions() -> bool:
        return await remote.contexts() == sessions

    await eventually(open_sessions)


async def test_the_worker_checks_the_browser_when_it_is_ready_and_when_asked_again(
    broker: Redis, celery_app: Celery, remote: Remote, tmp_path: Path
) -> None:
    log = tmp_path / "browser.log"

    async with browser_worker(celery_app, log, remote.port):
        await logged(log, ANSWERS)
        send(celery_app, CHECK_BROWSER_TASK)
        send(celery_app, CHECK_BROWSER_TASK)
        await logged(log, ANSWERS, times=3)

    assert log.read_text().count(ANSWERS) == 3
    assert " ERROR " not in log.read_text()


async def test_without_a_browser_one_line_says_so_and_the_worker_goes_on(
    broker: Redis, celery_app: Celery, playwright: Playwright, tmp_path: Path
) -> None:
    log = tmp_path / "browser.log"
    port = free_port()

    async with browser_worker(celery_app, log, port) as worker:
        await logged(log, UNUSABLE)
        assert await answers_ping(celery_app)
        [line] = [line for line in log.read_text().splitlines() if " ERROR " in line]
        assert f"no browser answered at localhost:{port}" in line
        assert "BROWSER_HOST" in line
        assert "Traceback" not in log.read_text()

        browser = await launch(playwright, port)
        send(celery_app, CHECK_BROWSER_TASK)
        await logged(log, ANSWERS)
        await browser.close()

        assert worker.returncode is None


async def test_each_browser_that_is_used_is_checked_and_named(
    broker: Redis, celery_app: Celery, remote: Remote, tmp_path: Path
) -> None:
    log = tmp_path / "browser.log"
    missing = {"LIGHTPANDA_HOST": "localhost", "LIGHTPANDA_PORT": str(free_port())}

    async with browser_worker(
        celery_app, log, remote.port, BROWSER_PROVIDER="lightpanda", **missing
    ):
        await logged(log, re.escape(f"{ANSWERS} (chromium)"))

    [line] = [line for line in log.read_text().splitlines() if " ERROR " in line]
    assert f"{UNUSABLE} (lightpanda)" in line
    assert "COMPOSE_PROFILES" in line


async def test_sessions_are_limited_and_delay_no_other_queue(
    broker: Redis, celery_app: Celery, remote: Remote, tmp_path: Path
) -> None:
    log, quick = tmp_path / "browser.log", tmp_path / "quick.log"
    seen: list[int] = []

    async with (
        browser_worker(celery_app, log, remote.port, BROWSER_SESSIONS_AT_ONCE="2"),
        running_worker(celery_app, quick),
    ):
        await logged(log, ANSWERS)
        for _ in range(4):
            send(celery_app, "probe.hold", 4)
        await holds(remote, 2)
        celery_app.send_task("probe.attempt", ("while-the-browser-is-busy", 0))
        await logged(quick, r"probe\.attempt\[[^\]]+\] succeeded")
        assert await remote.contexts() == 2

        async def all_done() -> bool:
            seen.append(await remote.contexts())
            return occurrences(log, r"probe\.hold\[[^\]]+\] succeeded") == 4

        await eventually(all_done, 40)

    assert max(seen) == 2


async def test_a_task_without_limits_of_its_own_is_not_held_to_those_of_quick_work(
    broker: Redis, celery_app: Celery, remote: Remote, tmp_path: Path
) -> None:
    log = tmp_path / "browser.log"
    longer_than_quick_work = int(WORKER_ENVIRONMENT["TASK_SOFT_TIME_LIMIT_SECONDS"]) + 2

    async with browser_worker(celery_app, log, remote.port):
        await logged(log, ANSWERS)
        send(celery_app, "probe.hold", longer_than_quick_work)
        await logged(log, r"probe\.hold\[[^\]]+\] succeeded")

    assert "time limit" not in log.read_text().lower()


async def test_stopping_the_worker_mid_session_leaves_nothing_and_keeps_the_message(
    broker: Redis, celery_app: Celery, remote: Remote, tmp_path: Path
) -> None:
    log = tmp_path / "browser.log"

    async with browser_worker(celery_app, log, remote.port) as worker:
        await logged(log, ANSWERS)
        send(celery_app, "probe.hold", 600)
        await holds(remote, 1)
        assert drivers_in_group(worker.pid) == 1

        worker.terminate()
        async with asyncio.timeout(25):
            await worker.wait()

    await eventually(remote.has_no_context)

    async def no_driver() -> bool:
        return drivers_in_group(worker.pid) == 0

    await eventually(no_driver)
    assert broker.llen(BROWSER_QUEUE) == 1


async def test_the_soft_limit_ends_a_session_and_the_next_task_runs(
    broker: Redis, celery_app: Celery, remote: Remote, tmp_path: Path
) -> None:
    log = tmp_path / "browser.log"

    async with browser_worker(
        celery_app,
        log,
        remote.port,
        BROWSER_SESSIONS_AT_ONCE="1",
        BROWSER_SESSION_SECONDS="1",
        APPLICATION_PAGE_LOAD_SECONDS="0.1",
        APPLICATION_PAGE_STEP_SECONDS="0.1",
        BROWSER_TASK_DEADLINE_SECONDS="11",
        BROWSER_TASK_SOFT_TIME_LIMIT_SECONDS="12",
        BROWSER_TASK_TIME_LIMIT_SECONDS="40",
    ) as worker:
        await logged(log, ANSWERS)
        send(celery_app, "probe.block")
        await logged(log, r"probe\.block\[[^\]]+\] raised")
        await eventually(remote.has_no_context)

        async def no_driver() -> bool:
            return drivers_in_group(worker.pid) == 0

        await eventually(no_driver)
        send(celery_app, CHECK_BROWSER_TASK)
        await logged(log, ANSWERS, times=2)

    assert "Soft time limit (12s) exceeded for probe.block" in log.read_text()


async def test_the_soft_limit_closes_the_session_of_a_job_that_was_waiting(
    broker: Redis, celery_app: Celery, remote: Remote, tmp_path: Path
) -> None:
    log = tmp_path / "browser.log"

    async with browser_worker(celery_app, log, remote.port, BROWSER_SESSIONS_AT_ONCE="1") as worker:
        await logged(log, ANSWERS)
        send(celery_app, "probe.wait")
        await logged(log, r"probe\.wait\[[^\]]+\] raised")
        await eventually(remote.has_no_context)

        async def no_driver() -> bool:
            return drivers_in_group(worker.pid) == 0

        await eventually(no_driver)
        send(celery_app, CHECK_BROWSER_TASK)
        await logged(log, ANSWERS, times=2)

    assert "Soft time limit (5s) exceeded for probe.wait" in log.read_text()


async def test_a_browser_that_dies_fails_the_task_and_the_next_one_runs(
    broker: Redis,
    celery_app: Celery,
    remote: Remote,
    playwright: Playwright,
    tmp_path: Path,
) -> None:
    log = tmp_path / "browser.log"

    async with browser_worker(celery_app, log, remote.port):
        await logged(log, ANSWERS)
        send(celery_app, "probe.hold", 600)
        await holds(remote, 1)
        control = await remote.browser.new_browser_cdp_session()
        with suppress(Error):
            await control.send("Browser.crash")
        await logged(log, "BrowserGoneError")

        replacement = await launch(playwright, remote.port)
        send(celery_app, CHECK_BROWSER_TASK)
        await logged(log, ANSWERS, times=2)
        await replacement.close()


async def test_what_was_typed_into_a_page_is_never_logged(
    broker: Redis, celery_app: Celery, remote: Remote, tmp_path: Path
) -> None:
    log = tmp_path / "browser.log"

    async with browser_worker(celery_app, log, remote.port, BROWSER_SESSIONS_AT_ONCE="1"):
        await logged(log, ANSWERS)
        for probe in (
            "page_error",
            "listener_error",
            "gone_from_a_page_error",
            "cancelled_from_a_page_error",
            "forgotten_failure",
        ):
            send(celery_app, f"probe.{probe}")
        await logged(log, r"probe\.forgotten_failure\[[^\]]+\] succeeded")

    text = log.read_text()
    assert "raised unexpected: BrowserWorkBrokeError('Error')" in text
    assert "An error in the background of the browser work (Error)" in text
    assert "Playwright reported a problem (Error)" in text
    assert "Playwright reported a problem (no error)" in text
    assert "raised unexpected: BrowserGoneError" in text
    assert "raised unexpected: BrowserWorkBrokeError('CancelledError')" in text
    assert PRIVATE_WORDS not in text
