from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda

from applywell.clients.chat_model import (
    AnswerDefaults,
    CutOffAnswerError,
    InvalidModelAnswerError,
    ModelProviderError,
    structured_model,
)
from applywell.config import Settings
from applywell.prompts.resume_facts import RESUME_FACTS_PROMPT
from applywell.schemas.resume_answer import ResumeAnswer

# Copying, not writing: the same resume should give the same facts.
COPYING_TEMPERATURE = 0.0
# A two-page resume takes some 3,000 tokens, reasoning included, at low effort.
ANSWER_ROOM_TOKENS = 4096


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
        defaults = AnswerDefaults(
            temperature=temperature,
            max_output_tokens=ANSWER_ROOM_TOKENS,
            reasoning_effort="low",
        )
        model = structured_model(settings, ResumeAnswer, defaults=defaults)
        return prompt | model

    first = attempt(COPYING_TEMPERATURE)
    # Asked the same way again it repeats its mistake, so the second try is at the usual randomness.
    second = attempt(None)

    async def answer(inputs: dict[str, str], config: RunnableConfig) -> ResumeAnswer:
        try:
            return await first.ainvoke(inputs, config)
        except CutOffAnswerError:
            # The same room would cut it again.
            raise
        except InvalidModelAnswerError as error:
            refused = error
        try:
            return await second.ainvoke(inputs, config)
        except ModelProviderError:
            # The first answer is what happened to this resume; this hides only the second try.
            pass
        raise refused

    return RunnableLambda(answer)
