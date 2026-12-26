"""A model call that copies from a text: a prompt, a schema and one second try."""

from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda
from pydantic import BaseModel

from applywell.clients.chat_model import (
    AnswerDefaults,
    CutOffAnswerError,
    InvalidModelAnswerError,
    ModelProviderError,
    structured_model,
)
from applywell.config import Settings

# Copying, not writing: the same resume should give the same facts.
COPYING_TEMPERATURE = 0.0


def copying_chain[AnswerT: BaseModel](
    settings: Settings,
    prompt: ChatPromptTemplate,
    schema: type[AnswerT],
    *,
    room_tokens: int,
    reports_first_refusal: bool,
) -> Runnable[dict[str, str], AnswerT]:
    """`reports_first_refusal`: a provider that fails the second try is not what is raised."""
    format_instructions = ""
    if settings.llm_structured_output_method == "json_mode":
        parser: PydanticOutputParser[AnswerT] = PydanticOutputParser(pydantic_object=schema)
        format_instructions = parser.get_format_instructions()
    asked = prompt.partial(format_instructions=format_instructions)

    def attempt(temperature: float | None) -> Runnable[dict[str, str], AnswerT]:
        defaults = AnswerDefaults(
            temperature=temperature, max_output_tokens=room_tokens, reasoning_effort="low"
        )
        return asked | structured_model(settings, schema, defaults=defaults)

    first = attempt(COPYING_TEMPERATURE)
    # Asked the same way again it repeats its mistake, so the second try is at the usual randomness.
    second = attempt(None)

    async def answer(inputs: dict[str, str], config: RunnableConfig) -> AnswerT:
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
            if not reports_first_refusal:
                raise
        raise refused

    return RunnableLambda(answer)
