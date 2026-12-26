from langchain_core.runnables import Runnable

from applywell.chains.copying import copying_chain
from applywell.config import Settings
from applywell.prompts.resume_facts import RESUME_FACTS_PROMPT
from applywell.schemas.resume_answer import ResumeAnswer

# A two-page resume takes some 3,000 tokens, reasoning included, at low effort.
ANSWER_ROOM_TOKENS = 4096


def resume_facts_chain(settings: Settings) -> Runnable[dict[str, str], ResumeAnswer]:
    """Takes `resume` and `nonce`, the unguessable part of the tags around the resume."""
    return copying_chain(
        settings,
        RESUME_FACTS_PROMPT,
        ResumeAnswer,
        room_tokens=ANSWER_ROOM_TOKENS,
        reports_first_refusal=True,
    )
