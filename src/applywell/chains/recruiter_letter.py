from langchain_core.runnables import Runnable

from applywell.chains.copying import copying_chain
from applywell.config import Settings
from applywell.prompts.recruiter_letter import REVIEW_LETTER_PROMPT, WRITE_LETTER_PROMPT
from applywell.schemas.letter_draft import LetterDraft, LetterReview

# Three sentences or three verdicts, and the reasoning at low effort.
LETTER_ROOM_TOKENS = 2000


def write_letter_chain(settings: Settings) -> Runnable[dict[str, str], LetterDraft]:
    """Takes `job`, `facts` and `nonce`, the unguessable part of the tags."""
    return copying_chain(
        settings,
        WRITE_LETTER_PROMPT,
        LetterDraft,
        room_tokens=LETTER_ROOM_TOKENS,
        reports_first_refusal=False,
    )


def review_letter_chain(settings: Settings) -> Runnable[dict[str, str], LetterReview]:
    """Takes `sentences`, each with the facts it rests on."""
    return copying_chain(
        settings,
        REVIEW_LETTER_PROMPT,
        LetterReview,
        room_tokens=LETTER_ROOM_TOKENS,
        reports_first_refusal=False,
    )
