from langchain_core.runnables import Runnable

from applywell.chains.copying import copying_chain
from applywell.config import Settings
from applywell.prompts.interview import INTERVIEW_QUESTIONS_PROMPT
from applywell.schemas.interview_draft import InterviewDraft

# Twelve questions with their numbers, and the reasoning at low effort.
QUESTIONS_ROOM_TOKENS = 3000


def interview_questions_chain(settings: Settings) -> Runnable[dict[str, str], InterviewDraft]:
    """Takes `job`, `facts` and `nonce`, the unguessable part of the tags."""
    return copying_chain(
        settings,
        INTERVIEW_QUESTIONS_PROMPT,
        InterviewDraft,
        room_tokens=QUESTIONS_ROOM_TOKENS,
        reports_first_refusal=False,
    )
