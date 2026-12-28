from langchain_core.runnables import Runnable

from applywell.chains.copying import copying_chain
from applywell.config import Settings
from applywell.prompts.post_contacts import POST_CONTACTS_PROMPT
from applywell.schemas.post_contacts import SortedAddresses

# Eight addresses with a word each, and the reasoning at low effort.
SORTING_ROOM_TOKENS = 1500


def sort_addresses_chain(settings: Settings) -> Runnable[dict[str, str], SortedAddresses]:
    """Takes `title`, `addresses` and `nonce`, the unguessable part of the tags."""
    return copying_chain(
        settings,
        POST_CONTACTS_PROMPT,
        SortedAddresses,
        room_tokens=SORTING_ROOM_TOKENS,
        reports_first_refusal=False,
    )
