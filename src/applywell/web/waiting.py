import math


def in_minutes(seconds: float) -> str:
    minutes = math.ceil(seconds / 60)
    return f"{minutes} {'minute' if minutes == 1 else 'minutes'}"
