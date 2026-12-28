from langchain_core.runnables import Runnable

from applywell.chains.copying import copying_chain
from applywell.config import Settings
from applywell.prompts.page_copy import PAGE_COPY_PROMPT
from applywell.schemas.page_copy import PageCopy

# A full page takes some 1,500 tokens; a model that reasons first needs the rest.
COPY_ROOM_TOKENS = 4096


def page_copy_chain(settings: Settings) -> Runnable[dict[str, str], PageCopy]:
    """Takes `picture`, a JPEG file in base64, and asks the vision model."""
    return copying_chain(
        settings.for_pictures(),
        PAGE_COPY_PROMPT,
        PageCopy,
        room_tokens=COPY_ROOM_TOKENS,
        reports_first_refusal=False,
    )
