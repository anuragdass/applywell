import asyncio
import contextlib
from collections.abc import Callable, Coroutine

from job_agent.config import Settings
from job_agent.db.connection import Database

WORKER_APPLICATION_NAME = "job_agent-worker"


class WorkerRuntime:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.database = Database(
            settings,
            WORKER_APPLICATION_NAME,
            settings.worker_db_pool_size,
            settings.worker_db_max_overflow,
        )
        self._loop = asyncio.new_event_loop()

    def run[T](self, coroutine: Coroutine[object, None, T]) -> T:
        task = self._loop.create_task(self._within_deadline(coroutine))
        try:
            return self._loop.run_until_complete(task)
        except BaseException:
            # A time limit raised by a signal can leave the loop with the coroutine unfinished.
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    self._loop.run_until_complete(task)
            raise

    async def _within_deadline[T](self, coroutine: Coroutine[object, None, T]) -> T:
        # Cancelling inside the loop is safe; the signal behind the soft time limit is not.
        async with asyncio.timeout(self.settings.task_deadline_seconds):
            return await coroutine

    def close(self) -> None:
        self.run(self.database.dispose())
        self._loop.close()


_runtimes: list[WorkerRuntime] = []


def open_runtime(settings: Settings) -> None:
    _runtimes.append(WorkerRuntime(settings))


def close_runtime() -> None:
    while _runtimes:
        _runtimes.pop().close()


def run_in_worker[T](job: Callable[[WorkerRuntime], Coroutine[object, None, T]]) -> T:
    if not _runtimes:
        raise RuntimeError("This process has no worker runtime")
    runtime = _runtimes[0]
    return runtime.run(job(runtime))
