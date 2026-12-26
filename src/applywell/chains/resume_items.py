from langchain_core.runnables import Runnable

from applywell.chains.copying import copying_chain
from applywell.config import Settings
from applywell.prompts.resume_items import RESUME_ITEMS_PROMPT
from applywell.schemas.resume_answer import ResumeItems

# As much as the first call, so that a long list of skills fits.
ITEMS_ROOM_TOKENS = 4096


def resume_items_chain(settings: Settings) -> Runnable[dict[str, str], ResumeItems]:
    """Takes `lines` and `nonce`. A provider's failure is raised, so that the reading waits."""
    return copying_chain(
        settings,
        RESUME_ITEMS_PROMPT,
        ResumeItems,
        room_tokens=ITEMS_ROOM_TOKENS,
        reports_first_refusal=False,
    )
