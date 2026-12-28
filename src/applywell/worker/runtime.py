import asyncio
import contextlib
from collections.abc import Callable, Coroutine

import httpx2

from applywell.clients.mail import MailClient
from applywell.clients.personal_mail import PersonalMail
from applywell.config import Settings
from applywell.db.connection import Database
from applywell.services.push_alerts import PushAlerts
from applywell.services.secret_storage import SecretStorage

WORKER_APPLICATION_NAME = "applywell-worker"


class WorkerRuntime:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.database = Database(
            settings,
            WORKER_APPLICATION_NAME,
            settings.worker_db_pool_size,
            settings.worker_db_max_overflow,
        )
        self.alerts = PushAlerts(self.database, httpx2.AsyncHTTPTransport(), settings)
        self.mail = MailClient(settings)
        self.personal_mail = PersonalMail(settings.smtp_timeout_seconds)
        self.secrets = SecretStorage(settings.encryption_keys)
        self._loop = asyncio.new_event_loop()
        self.http = self.run(open_http_client(), settings.task_deadline_seconds)

    def run[T](self, coroutine: Coroutine[object, None, T], deadline_seconds: float) -> T:
        task = self._loop.create_task(_within(deadline_seconds, coroutine))
        try:
            return self._loop.run_until_complete(task)
        except BaseException:
            # A time limit raised by a signal can leave the loop with the coroutine unfinished.
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    self._loop.run_until_complete(task)
            raise

    def close(self) -> None:
        self.run(self.http.aclose(), self.settings.task_deadline_seconds)
        self.run(self.alerts.aclose(), self.settings.task_deadline_seconds)
        self.run(self.database.dispose(), self.settings.task_deadline_seconds)
        self._loop.close()


async def _within[T](deadline_seconds: float, coroutine: Coroutine[object, None, T]) -> T:
    # Cancelling inside the loop is safe; the signal behind the soft time limit is not.
    async with asyncio.timeout(deadline_seconds):
        return await coroutine


async def open_http_client() -> httpx2.AsyncClient:
    return httpx2.AsyncClient()


_runtimes: list[WorkerRuntime] = []


def open_runtime(runtime: WorkerRuntime) -> None:
    _runtimes.append(runtime)


def close_runtime() -> None:
    while _runtimes:
        _runtimes.pop().close()


def run_in_worker[T](job: Callable[[WorkerRuntime], Coroutine[object, None, T]]) -> T:
    runtime = process_runtime()
    return runtime.run(job(runtime), runtime.settings.task_deadline_seconds)


def run_slow_in_worker[T](job: Callable[[WorkerRuntime], Coroutine[object, None, T]]) -> T:
    runtime = process_runtime()
    return runtime.run(job(runtime), runtime.settings.slow_task_deadline_seconds)


def process_runtime() -> WorkerRuntime:
    if not _runtimes:
        raise RuntimeError("This process has no worker runtime")
    return _runtimes[0]
