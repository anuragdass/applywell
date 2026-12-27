from langchain_core.runnables import Runnable

from applywell.chains.copying import copying_chain
from applywell.config import Settings
from applywell.prompts.posting_requirements import POSTING_REQUIREMENTS_PROMPT
from applywell.schemas.posting_answer import PostingAnswer

# Some forty items take under 1,500 tokens; reasoning at low effort has the rest.
ANSWER_ROOM_TOKENS = 3000


def posting_requirements_chain(settings: Settings) -> Runnable[dict[str, str], PostingAnswer]:
    """Takes `posting` and `nonce`, the unguessable part of the tags around the posting."""
    return copying_chain(
        settings,
        POSTING_REQUIREMENTS_PROMPT,
        PostingAnswer,
        room_tokens=ANSWER_ROOM_TOKENS,
        # A quota or outage on the second try says when to ask again, so it is what is raised.
        reports_first_refusal=False,
    )
