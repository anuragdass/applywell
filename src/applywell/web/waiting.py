import math

# From here on a count of minutes is harder to read than one of hours.
MINUTES_SAID_AS_MINUTES = 120


def wait_in_words(seconds: float) -> str:
    minutes = math.ceil(seconds / 60)
    if minutes < MINUTES_SAID_AS_MINUTES:
        return f"{minutes} {'minute' if minutes == 1 else 'minutes'}"
    return f"{math.ceil(minutes / 60)} hours"
