import time
from collections import deque
from collections.abc import Callable


class AttemptLimiter:
    def __init__(
        self,
        max_attempts: int,
        window_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_attempts = max_attempts
        self._window = window_seconds
        self._clock = clock
        self._attempts: deque[float] = deque()

    def acquire(self) -> float | None:
        now = self._clock()
        while self._attempts and now - self._attempts[0] >= self._window:
            self._attempts.popleft()
        if len(self._attempts) >= self._max_attempts:
            return self._window - (now - self._attempts[0])
        self._attempts.append(now)
        return None

    def reset(self) -> None:
        self._attempts.clear()
