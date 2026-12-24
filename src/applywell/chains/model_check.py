from applywell.clients.chat_model import build_chat_model, structured_chain
from applywell.config import Settings
from applywell.prompts.model_check import MODEL_CHECK_PROMPT
from applywell.schemas.llm import ModelChoice, SumAnswer

FIRST_NUMBER = 17
SECOND_NUMBER = 25


async def answers_correctly(settings: Settings, choice: ModelChoice) -> bool:
    """Ask one model, without any fallback, and say whether its answer is right."""
    chain = MODEL_CHECK_PROMPT | structured_chain(
        [build_chat_model(settings, choice)],
        SumAnswer,
        method=settings.llm_structured_output_method,
        max_retries=settings.llm_max_retries,
        timeout_seconds=settings.llm_timeout_seconds,
    )
    answer = await chain.ainvoke({"first": FIRST_NUMBER, "second": SECOND_NUMBER})
    return answer.total == FIRST_NUMBER + SECOND_NUMBER
