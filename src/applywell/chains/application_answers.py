from langchain_core.runnables import Runnable

from applywell.chains.copying import copying_chain
from applywell.config import Settings
from applywell.prompts.application_answers import ANSWER_FORM_PROMPT, REVIEW_ANSWERS_PROMPT
from applywell.schemas.form_draft import FormDraft, FormReview

# A dozen answers with a few sentences each, and the reasoning at low effort.
ANSWER_ROOM_TOKENS = 3000
REVIEW_ROOM_TOKENS = 2000


def answer_form_chain(settings: Settings) -> Runnable[dict[str, str], FormDraft]:
    """Takes `today`, `facts`, `questions` and `nonce`, the unguessable part of the tags."""
    return copying_chain(
        settings,
        ANSWER_FORM_PROMPT,
        FormDraft,
        room_tokens=ANSWER_ROOM_TOKENS,
        reports_first_refusal=False,
    )


def review_answers_chain(settings: Settings) -> Runnable[dict[str, str], FormReview]:
    """Takes `today`, `answers` and `nonce`, the unguessable part of the tags."""
    return copying_chain(
        settings,
        REVIEW_ANSWERS_PROMPT,
        FormReview,
        room_tokens=REVIEW_ROOM_TOKENS,
        reports_first_refusal=False,
    )
