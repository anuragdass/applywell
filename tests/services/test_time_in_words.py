import pytest

from applywell.services.time_in_words import wait_in_words


@pytest.mark.parametrize(
    ("seconds", "words"),
    [
        (1, "1 minute"),
        (61, "2 minutes"),
        (119 * 60, "119 minutes"),
        (120 * 60, "2 hours"),
        (120 * 60 + 1, "2 hours and 1 minute"),
        (24 * 3600, "24 hours"),
    ],
)
def test_a_wait_is_said_without_rounding_up_an_hour(seconds: float, words: str) -> None:
    assert wait_in_words(seconds) == words
