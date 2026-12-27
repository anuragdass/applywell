"""Says of how many shown jobs only the title, the skills and the years have been compared."""

from applywell import PRODUCT_NAME
from applywell.config import Settings


def reads_postings(settings: Settings) -> bool:
    return bool(settings.chat_models()) and settings.posting_reading_per_day > 0


def unread_sentence(*, unread: int, shown: int, paused: bool, reads: bool) -> str | None:
    if not unread:
        return None
    if shown == 1:
        which = "This job has not been read in full, so only its"
    elif unread == shown:
        which = "The jobs on this page have not been read in full, so only their"
    elif unread == 1:
        which = "1 of the jobs on this page has not been read in full, so only its"
    else:
        which = f"{unread} of the jobs on this page have not been read in full, so only their"
    return f"{which} title, place, skills and years were compared. {_what_comes(paused, reads)}"


def _what_comes(paused: bool, reads: bool) -> str:
    if not reads:
        return "Reading jobs in full needs an AI, and none is set up for it."
    if paused:
        return f"None are read while {PRODUCT_NAME} is paused."
    return "The best fits are read first, a few at a time."
