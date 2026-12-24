from applywell.services.rate_limit import AttemptLimiter


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_attempts_are_limited_until_the_window_passes() -> None:
    clock = Clock()
    limiter = AttemptLimiter(2, 60, clock)

    assert limiter.acquire() is None
    clock.now = 10
    assert limiter.acquire() is None
    assert limiter.acquire() == 50
    clock.now = 60
    assert limiter.acquire() is None


def test_reset_clears_the_attempts() -> None:
    limiter = AttemptLimiter(1, 60)
    limiter.acquire()

    limiter.reset()

    assert limiter.acquire() is None
