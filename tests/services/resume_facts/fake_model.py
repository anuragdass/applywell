from collections.abc import Awaitable, Callable, Sequence
from typing import override

from langchain_core.callbacks import (
    AsyncCallbackManagerForLLMRun,
    CallbackManagerForLLMRun,
)
from langchain_core.language_models import LanguageModelInput
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatResult
from langchain_core.runnables import Runnable
from pydantic import Field


class FakeModel(GenericFakeChatModel):
    prompts: list[list[BaseMessage]] = Field(default_factory=list)
    failure: Exception | None = None
    meanwhile: Callable[[], Awaitable[object]] | None = None

    @override
    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: object,
    ) -> ChatResult:
        if self.meanwhile:
            await self.meanwhile()
        return await super()._agenerate(messages, stop, run_manager, **kwargs)

    @override
    def bind_tools(
        self, tools: Sequence[object], *, tool_choice: str | None = None, **kwargs: object
    ) -> Runnable[LanguageModelInput, AIMessage]:
        return self

    @override
    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: object,
    ) -> ChatResult:
        self.prompts.append(messages)
        if self.failure:
            raise self.failure
        return super()._generate(messages, stop, run_manager, **kwargs)


type UseModel = Callable[..., FakeModel]


def items_reply(*values: str, kind: str = "skill") -> AIMessage:
    items = [{"text": value, "kind": kind} for value in values]
    return reply({"items": items}, "ResumeItems")


def reply(answer: dict[str, object], schema: str = "ResumeAnswer") -> AIMessage:
    call = {"name": schema, "args": answer, "id": "call"}
    return AIMessage(
        content="", tool_calls=[call], response_metadata={"finish_reason": "tool_calls"}
    )
