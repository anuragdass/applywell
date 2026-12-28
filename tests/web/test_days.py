from datetime import UTC, datetime, timedelta, timezone

import pytest

from applywell.web.days import ShownDay

NOW = datetime(2026, 12, 25, 1, tzinfo=timezone(timedelta(hours=5, minutes=30)))
WEST = datetime(2026, 12, 24, 22, tzinfo=timezone(timedelta(hours=-8)))


@pytest.mark.parametrize(
    ("published", "day", "age", "date_words"),
    [
        (NOW, "2026-12-25", "today", "25 December"),
        (datetime(2026, 12, 24, 19, tzinfo=UTC), "2026-12-25", "today", "25 December"),
        (datetime(2026, 12, 24, 18, tzinfo=UTC), "2026-12-24", "yesterday", "24 December"),
        (NOW - timedelta(days=13), "2026-12-12", "13 days ago", "12 December"),
        (NOW - timedelta(days=14), "2026-12-11", "2 weeks ago", "11 December"),
        (NOW - timedelta(days=59), "2026-10-27", "8 weeks ago", "27 October"),
        (NOW - timedelta(days=60), "2026-10-26", "2 months ago", "26 October"),
        (NOW - timedelta(days=729), "2024-12-26", "24 months ago", "26 December 2024"),
        (NOW - timedelta(days=730), "2024-12-25", "2 years ago", "25 December 2024"),
        (NOW + timedelta(days=30), "2027-01-24", None, "24 January 2027"),
        (datetime.max.replace(tzinfo=UTC), "9999-12-31", None, "31 December 9999"),
    ],
)
def test_a_date_is_given_in_words_and_exactly(
    published: datetime, day: str, age: str | None, date_words: str
) -> None:
    shown = ShownDay.seen_from(NOW, published)

    assert (shown.day.isoformat(), shown.age_words, shown.date_words) == (day, age, date_words)


@pytest.mark.parametrize(
    ("now", "ahead", "day", "age"),
    [
        (NOW, timedelta(minutes=1), "2026-12-25", "today"),
        (NOW, timedelta(minutes=30), "2026-12-25", "today"),
        (NOW, timedelta(hours=23), "2026-12-26", None),
        (WEST, timedelta(minutes=10), "2026-12-24", "today"),
        (WEST, timedelta(hours=2), "2026-12-25", None),
    ],
)
def test_a_moment_just_ahead_falls_on_the_day_of_the_person(
    now: datetime, ahead: timedelta, day: str, age: str | None
) -> None:
    shown = ShownDay.seen_from(now, (now + ahead).astimezone(UTC))

    assert (shown.day.isoformat(), shown.age_words) == (day, age)
