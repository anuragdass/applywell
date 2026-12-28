import math

# From here on a count of minutes is harder to read than one of hours.
MINUTES_SAID_AS_MINUTES = 120


def wait_in_words(seconds: float) -> str:
    minutes = math.ceil(seconds / 60)
    if minutes < MINUTES_SAID_AS_MINUTES:
        return _counted(minutes, "minute")
    hours, rest = divmod(minutes, 60)
    if not rest:
        return _counted(hours, "hour")
    return f"{_counted(hours, 'hour')} and {_counted(rest, 'minute')}"


def _counted(number: int, unit: str) -> str:
    return f"{number} {unit}{'' if number == 1 else 's'}"
