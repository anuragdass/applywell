from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

_LONGEST_RETRY_AFTER_SECONDS = 86_400.0


def retry_after_seconds(value: str | None) -> float | None:
    if value is None:
        return None
    if value.isascii() and value.isdigit():
        return min(float(value), _LONGEST_RETRY_AFTER_SECONDS)
    try:
        moment = parsedate_to_datetime(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    remaining = (moment - datetime.now(UTC)).total_seconds()
    return min(max(0.0, remaining), _LONGEST_RETRY_AFTER_SECONDS)
