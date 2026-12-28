from asyncio import get_running_loop, sleep

from langchain_core.runnables import Runnable

from applywell.clients.chat_model import QuotaUsedUpError
from applywell.config import Settings

# A limit that asks for longer is left to the next reading.
LONGEST_SHORT_WAIT_SECONDS = 60


class ResumeQuestions:
    """The model calls of one reading, which share its time. Made when the reading begins."""

    def __init__(self, settings: Settings) -> None:
        self._give_up_at = get_running_loop().time() + settings.slow_task_deadline_seconds
        self._answer_seconds = settings.llm_timeout_seconds
        self._has_an_answer = False

    async def ask[AnswerT](
        self, chain: Runnable[dict[str, str], AnswerT], inputs: dict[str, str]
    ) -> AnswerT:
        try:
            answer = await chain.ainvoke(inputs)
        except QuotaUsedUpError as error:
            wait = error.wait_seconds
            # An earlier answer is in memory, so a short limit costs less to wait out here.
            if not self._has_an_answer or wait is None or wait > LONGEST_SHORT_WAIT_SECONDS:
                raise
            if get_running_loop().time() + wait + self._answer_seconds >= self._give_up_at:
                raise
            await sleep(wait)
            answer = await chain.ainvoke(inputs)
        self._has_an_answer = True
        return answer
