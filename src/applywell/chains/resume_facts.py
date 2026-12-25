from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.runnables import Runnable

from applywell.clients.chat_model import InvalidModelAnswerError, structured_model
from applywell.config import Settings
from applywell.prompts.resume_facts import RESUME_FACTS_PROMPT
from applywell.schemas.resume_answer import ResumeAnswer

# Copying, not writing: the same resume should give the same facts.
COPYING_TEMPERATURE = 0.0


def resume_facts_chain(settings: Settings) -> Runnable[dict[str, str], ResumeAnswer]:
    """Takes `resume` and `nonce`, the unguessable part of the tags around the resume."""
    format_instructions = ""
    if settings.llm_structured_output_method == "json_mode":
        parser: PydanticOutputParser[ResumeAnswer] = PydanticOutputParser(
            pydantic_object=ResumeAnswer
        )
        format_instructions = parser.get_format_instructions()
    prompt = RESUME_FACTS_PROMPT.partial(format_instructions=format_instructions)

    def attempt(temperature: float | None) -> Runnable[dict[str, str], ResumeAnswer]:
        model = structured_model(settings, ResumeAnswer, default_temperature=temperature)
        return prompt | model

    # Asked the same way again it repeats its mistake, so the second try is at the usual randomness.
    return attempt(COPYING_TEMPERATURE).with_fallbacks(
        [attempt(None)], exceptions_to_handle=(InvalidModelAnswerError,)
    )
