from langchain_core.runnables import Runnable

from applywell.chains.copying import copying_chain
from applywell.config import Settings
from applywell.prompts.tailoring import REVIEW_REWORDINGS_PROMPT, TAILOR_RESUME_PROMPT
from applywell.schemas.tailoring_draft import RewordingReview, TailoringDraft

# Eight long points and two lists of numbers, and the reasoning at low effort.
DRAFT_ROOM_TOKENS = 3000
REVIEW_ROOM_TOKENS = 2000


def tailor_resume_chain(settings: Settings) -> Runnable[dict[str, str], TailoringDraft]:
    """Takes `job`, `points`, `skills` and `nonce`, the unguessable part of the tags."""
    return copying_chain(
        settings,
        TAILOR_RESUME_PROMPT,
        TailoringDraft,
        room_tokens=DRAFT_ROOM_TOKENS,
        reports_first_refusal=False,
    )


def review_rewordings_chain(settings: Settings) -> Runnable[dict[str, str], RewordingReview]:
    """Takes `pairs`."""
    return copying_chain(
        settings,
        REVIEW_REWORDINGS_PROMPT,
        RewordingReview,
        room_tokens=REVIEW_ROOM_TOKENS,
        reports_first_refusal=False,
    )
