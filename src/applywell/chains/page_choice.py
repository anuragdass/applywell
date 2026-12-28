from langchain_core.runnables import Runnable

from applywell.chains.copying import copying_chain
from applywell.config import Settings
from applywell.prompts.page_choice import PAGE_CHOICE_PROMPT
from applywell.schemas.page_choice import PageChoices

# The answer is a few words; a model that reasons first needs the rest.
CHOICE_ROOM_TOKENS = 2048


def page_choice_chain(settings: Settings) -> Runnable[dict[str, str], PageChoices]:
    """Takes `pages` and `nonce`. A provider's failure is raised, so that the reading waits."""
    return copying_chain(
        settings,
        PAGE_CHOICE_PROMPT,
        PageChoices,
        room_tokens=CHOICE_ROOM_TOKENS,
        reports_first_refusal=False,
    )
