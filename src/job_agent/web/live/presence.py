import asyncio
from collections.abc import Callable

from job_agent.schemas.agent import WorkerStatus


class WorkerPresence:
    def __init__(self, timeout_seconds: float, on_change: Callable[[], None]) -> None:
        self._timeout = timeout_seconds
        self._on_change = on_change
        self._deadline: asyncio.TimerHandle | None = None
        self.status = WorkerStatus.STARTING

    def start(self) -> None:
        self._arm()
        self._change_to(WorkerStatus.STARTING)

    def suspend(self) -> None:
        # Without a listener no report can arrive, so silence says nothing about the worker.
        self.stop()
        self._change_to(WorkerStatus.STARTING)

    def heartbeat(self) -> None:
        self._arm()
        self._change_to(WorkerStatus.ONLINE)

    def stop(self) -> None:
        if self._deadline is not None:
            self._deadline.cancel()

    def _arm(self) -> None:
        self.stop()
        loop = asyncio.get_running_loop()
        self._deadline = loop.call_later(self._timeout, self._change_to, WorkerStatus.OFFLINE)

    def _change_to(self, status: WorkerStatus) -> None:
        if status is self.status:
            return
        self.status = status
        self._on_change()
