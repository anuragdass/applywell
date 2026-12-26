import asyncio
import logging
import os
import random
import time
import traceback
from collections.abc import Generator, Sequence
from typing import Literal, override

import httpx
import pytest
from langchain_anthropic import ChatAnthropic
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatResult
from langchain_core.prompt_values import StringPromptValue
from langchain_core.runnables import Runnable
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_groq import ChatGroq
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI
from langchain_openrouter import ChatOpenRouter
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from applywell.clients.chat_model import (
    LOGGERS_THAT_RECORD_PROMPTS,
    AiNotConfiguredError,
    CandidateModel,
    CutOffAnswerError,
    InvalidModelAnswerError,
    ModelInputError,
    ModelProviderError,
    RefusedKeyError,
    build_chat_model,
    longest_wait_seconds,
    structured_chain,
    structured_model,
)
from applywell.config import Settings, load_settings
from applywell.schemas.llm import Provider
from tests.clients.model_server import NORMAL_FINISH, ModelServer, model_server

KEY = "sk-very-secret-model-key"
PROMPT = "the private words of the person"
WRITTEN = "half a cover letter"
STRAY = "stray-value-from-another-tool"
PROVIDERS = ("groq", "google_genai", "openai", "anthropic", "openrouter", "ollama")
METHODS = ("function_calling", "json_schema", "json_mode")
EVERY_METHOD = [
    (provider, method)
    for provider in PROVIDERS
    for method in METHODS
    if method != "json_mode" or provider not in ("anthropic", "openrouter")
]
CUT_BY_LENGTH = {
    "groq": "length",
    "google_genai": "MAX_TOKENS",
    "openai": "length",
    "anthropic": "max_tokens",
    "openrouter": "length",
    "ollama": "length",
}
PARSED_ARGUMENTS = ("google_genai", "anthropic", "ollama")
CUT_OFF_REPLIES = (
    (f'{{"title": "{WRITTEN}', "cut"),
    (f'{{"title": "{WRITTEN}"}}', "cut"),
    (f'{{"title": "{WRITTEN}"}}', None),
    (f'{{"title": "{WRITTEN}', None),
    (f'{{"title": "{WRITTEN}', NORMAL_FINISH),
)
# Parsed tool arguments have no text that could be cut, so only the finish reason can tell.
CUT_OFF_CASES = [
    (provider, method, answer, finish)
    for provider, method in EVERY_METHOD
    for answer, finish in CUT_OFF_REPLIES
    if not (
        finish == NORMAL_FINISH and method == "function_calling" and provider in PARSED_ARGUMENTS
    )
]


class Job(BaseModel):
    """A job."""

    title: str = Field(description="The job title", max_length=20)


class TitledJob(Job):
    """A job whose schema has a title of its own."""

    model_config = ConfigDict(title="JobAnswer")


class Unrelated(BaseModel):
    """Something else that is validated while the model is called."""

    count: int


class FakeModel(GenericFakeChatModel):
    calls: int = 0
    failures: list[Exception] = Field(default_factory=list)

    @override
    def bind_tools(
        self,
        tools: Sequence[object],
        *,
        tool_choice: str | None = None,
        **kwargs: object,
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
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        return super()._generate(messages, stop, run_manager)


def tool_answer(args: dict[str, str], finish: str = "tool_calls") -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"name": "Job", "args": args, "id": "call"}],
        response_metadata={"finish_reason": finish},
    )


def answering(*titles: str) -> FakeModel:
    return FakeModel(messages=iter(tool_answer({"title": title}) for title in titles))


def failing(*failures: Exception) -> FakeModel:
    model = answering("Recovered")
    model.failures = list(failures)
    return model


def chain(*models: BaseChatModel, retries: int = 0) -> Runnable[LanguageModelInput, Job]:
    candidates = [CandidateModel(model, Provider.GROQ) for model in models]
    return structured_chain(candidates, Job, method=None, max_retries=retries, timeout_seconds=5)


def everything_an_error_carries(error: BaseException) -> str:
    assert error.__cause__ is None
    assert error.__context__ is None
    return "".join(traceback.format_exception(error)) + repr(error)


@pytest.fixture(autouse=True)
def environment(required_environment: None) -> Generator[None]:
    before = dict(os.environ)
    for name in LOGGERS_THAT_RECORD_PROMPTS:
        logging.getLogger(name).setLevel(logging.NOTSET)
    yield
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture
def server() -> Generator[ModelServer]:
    with model_server() as running:
        yield running


def configure(monkeypatch: pytest.MonkeyPatch, provider: str, **variables: str) -> Settings:
    monkeypatch.setenv("LLM_MODEL", f"{provider}:family/name:7b")
    if provider != "ollama":
        monkeypatch.setenv("LLM_API_KEY", KEY)
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    return load_settings()


def build(settings: Settings) -> BaseChatModel:
    return build_chat_model(settings, settings.chat_models()[0]).model


def against(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, provider: str, **variables: str
) -> Runnable[LanguageModelInput, Job]:
    variables = {"LLM_BASE_URL": server.url, "LLM_MAX_RETRIES": "0"} | variables
    return structured_model(configure(monkeypatch, provider, **variables), Job)


async def test_a_valid_answer_comes_out_as_the_schema() -> None:
    assert await chain(answering("Baker")).ainvoke(PROMPT) == Job(title="Baker")


@pytest.mark.parametrize(
    "prompt",
    [PROMPT, [HumanMessage(content=PROMPT)], [("user", PROMPT)], StringPromptValue(text=PROMPT)],
)
async def test_every_form_of_prompt_is_accepted(prompt: LanguageModelInput) -> None:
    assert await chain(answering("Baker")).ainvoke(prompt) == Job(title="Baker")


@pytest.mark.parametrize(
    "prompt",
    [
        [{"role": "user", "content": 5}],
        [{"role": "nobody", "content": PROMPT}],
        [{"content": PROMPT}],
        [5],
    ],
)
async def test_a_wrong_prompt_is_not_reported_as_a_wrong_answer(
    prompt: LanguageModelInput,
) -> None:
    model = answering("Baker")

    with pytest.raises(ModelInputError) as raised:
        await chain(model).ainvoke(prompt)

    assert model.calls == 0
    assert PROMPT not in everything_an_error_carries(raised.value)


@pytest.mark.parametrize(
    "message",
    [
        tool_answer({}),
        tool_answer({"title": "x" * 21}),
        tool_answer({"title": "Baker"}, finish="length"),
        AIMessage(content='{"title": "Baker"}', response_metadata={"finish_reason": "stop"}),
        AIMessage(content="", tool_calls=[{"name": "Job", "args": {"title": "a"}, "id": "c"}]),
    ],
)
async def test_an_answer_that_is_not_complete_and_valid_fails_without_the_fallback(
    message: AIMessage,
) -> None:
    fallback = answering("Baker")

    with pytest.raises(InvalidModelAnswerError, match="fits Job"):
        await chain(FakeModel(messages=iter([message])), fallback).ainvoke(PROMPT)

    assert fallback.calls == 0


async def test_the_fallback_answers_with_the_same_schema() -> None:
    primary = failing(RuntimeError("provider down"))

    assert await chain(primary, answering("Cook")).ainvoke(PROMPT) == Job(title="Cook")
    assert primary.calls == 1


async def test_the_caller_gets_the_failure_when_both_models_fail() -> None:
    models = failing(RuntimeError(PROMPT)), failing(ValueError(PROMPT))

    with pytest.raises(ModelProviderError, match="RuntimeError") as raised:
        await chain(*models).ainvoke(PROMPT)

    assert [model.calls for model in models] == [1, 1]
    assert PROMPT not in everything_an_error_carries(raised.value)


async def test_an_invalid_answer_from_the_fallback_fails_too() -> None:
    with pytest.raises(InvalidModelAnswerError) as raised:
        await chain(failing(RuntimeError(PROMPT)), answering("x" * 21)).ainvoke(PROMPT)

    assert PROMPT not in everything_an_error_carries(raised.value)


async def test_a_validation_error_about_something_else_is_a_provider_failure() -> None:
    with pytest.raises(ValidationError) as unrelated:
        Unrelated.model_validate({})

    assert await chain(failing(unrelated.value), answering("Cook")).ainvoke(PROMPT) == Job(
        title="Cook"
    )
    with pytest.raises(ModelProviderError, match="ValidationError"):
        await chain(failing(unrelated.value)).ainvoke(PROMPT)


async def test_a_parser_error_is_an_invalid_answer_without_the_fallback() -> None:
    fallback = answering("Cook")

    with pytest.raises(InvalidModelAnswerError, match="fits Job") as raised:
        await chain(failing(OutputParserException(PROMPT)), fallback).ainvoke(PROMPT)

    assert fallback.calls == 0
    assert PROMPT not in everything_an_error_carries(raised.value)


async def test_a_transient_failure_is_retried() -> None:
    model = failing(httpx.ReadTimeout("slow"))

    assert await chain(model, retries=1).ainvoke(PROMPT) == Job(title="Recovered")
    assert model.calls == 2


async def test_the_promised_longest_wait_matches_the_pauses_really_taken(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pauses: list[float] = []

    async def pause(seconds: float) -> None:
        pauses.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", pause)
    monkeypatch.setattr(random, "uniform", lambda _low, high: high)
    model = failing(*(httpx.ReadTimeout("slow") for _ in range(3)))

    await chain(model, retries=3).ainvoke(PROMPT)

    assert 4 * 60 + sum(pauses) == longest_wait_seconds(3, 60)


async def test_a_permanent_failure_is_not_retried() -> None:
    model = failing(PermissionError("refused"))

    with pytest.raises(ModelProviderError):
        await chain(model, retries=3).ainvoke(PROMPT)

    assert model.calls == 1


def test_without_a_model_the_ai_is_not_configured() -> None:
    with pytest.raises(AiNotConfiguredError, match="LLM_MODEL"):
        structured_model(load_settings(), Job)


def test_groq_is_built_from_the_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    model = build(configure(monkeypatch, "groq", LLM_TEMPERATURE="0.3", LLM_TIMEOUT_SECONDS="7"))

    assert isinstance(model, ChatGroq)
    assert model.model_name == "family/name:7b"
    assert model.groq_api_key is not None
    assert model.groq_api_key.get_secret_value() == KEY
    assert (model.temperature, model.request_timeout, model.max_retries) == (0.3, 7, 0)
    assert model.groq_api_base is None


def test_openai_is_built_from_the_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    model = build(configure(monkeypatch, "openai"))

    assert isinstance(model, ChatOpenAI)
    assert (model.model_name, model.max_retries, model.request_timeout) == (
        "family/name:7b",
        0,
        60,
    )
    assert model.temperature is None
    assert model.openai_api_base is None


def test_anthropic_is_built_from_the_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    model = build(configure(monkeypatch, "anthropic"))

    assert isinstance(model, ChatAnthropic)
    assert model.model == "family/name:7b"
    assert model.anthropic_api_key.get_secret_value() == KEY
    assert (model.default_request_timeout, model.max_retries) == (60, 0)
    assert model.anthropic_api_url == "https://api.anthropic.com"


def test_gemini_is_built_from_the_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    model = build(configure(monkeypatch, "google_genai"))

    assert isinstance(model, ChatGoogleGenerativeAI)
    assert model.model == "family/name:7b"
    assert (model.timeout, model.max_retries, model.vertexai) == (60, 1, False)
    assert model.base_url is None


def test_openrouter_is_built_from_the_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    model = build(configure(monkeypatch, "openrouter"))

    assert isinstance(model, ChatOpenRouter)
    assert model.model_name == "family/name:7b"
    assert (model.request_timeout, model.max_retries) == (60_000, 0)
    assert model.openrouter_api_base is None


def test_ollama_is_built_without_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    model = build(
        configure(monkeypatch, "ollama", LLM_BASE_URL="http://host.docker.internal:11434/v1/")
    )

    assert isinstance(model, ChatOllama)
    assert model.model == "family/name:7b"
    assert model.base_url == "http://host.docker.internal:11434"
    assert model.client_kwargs == {"timeout": 60}


@pytest.mark.parametrize(
    "case",
    [
        ("groq", "/openai/v1/", "/openai/v1/chat/completions"),
        ("google_genai", "/v1beta", "/v1beta/models/family/name:7b:generateContent"),
        ("openai", "/v1/", "/v1/chat/completions"),
        ("anthropic", "/v1", "/v1/messages"),
        ("openrouter", "/api/v1", "/api/v1/chat/completions"),
        ("ollama", "/v1", "/api/chat"),
    ],
)
async def test_each_provider_sends_only_the_configured_key_to_the_configured_server(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    caplog: pytest.LogCaptureFixture,
    case: tuple[str, str, str],
) -> None:
    provider, suffix, path = case
    for name in ("OPENAI_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OLLAMA_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.setenv(name, STRAY)
    caplog.set_level(logging.DEBUG)
    if provider == "ollama":
        monkeypatch.delenv("OLLAMA_API_KEY")
    model = against(monkeypatch, server, provider, LLM_BASE_URL=server.url + suffix)

    answer = await model.ainvoke(PROMPT)

    assert answer == Job(title="Baker")
    [request] = server.requests
    assert request.path == path
    assert (KEY in str(request.credentials)) is (provider != "ollama")
    assert STRAY not in str(request.credentials)
    assert KEY not in caplog.text
    assert PROMPT not in caplog.text


@pytest.mark.parametrize(("provider", "method"), EVERY_METHOD)
async def test_a_normal_finish_is_accepted_by_every_method(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, provider: str, method: str
) -> None:
    model = against(monkeypatch, server, provider, LLM_STRUCTURED_OUTPUT_METHOD=method)

    assert await model.ainvoke(PROMPT) == Job(title="Baker")


@pytest.mark.parametrize("case", CUT_OFF_CASES)
async def test_an_answer_that_may_be_cut_off_is_refused_by_every_method(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    case: tuple[str, str, str, str | None],
) -> None:
    provider, method, answer, finish = case
    server.answer = answer
    server.finish = CUT_BY_LENGTH[provider] if finish == "cut" else finish
    model = against(monkeypatch, server, provider, LLM_STRUCTURED_OUTPUT_METHOD=method)

    with pytest.raises(InvalidModelAnswerError) as raised:
        await model.ainvoke(PROMPT)

    assert len(server.requests) == 1
    assert isinstance(raised.value, CutOffAnswerError) is (finish == "cut")
    assert WRITTEN not in everything_an_error_carries(raised.value)


@pytest.mark.parametrize("method", METHODS)
async def test_an_openai_model_on_the_responses_api_is_held_to_the_same_rule(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, method: str
) -> None:
    model = against(
        monkeypatch,
        server,
        "openai",
        LLM_MODEL="openai:gpt-5.5-pro",
        LLM_STRUCTURED_OUTPUT_METHOD=method,
    )

    assert await model.ainvoke(PROMPT) == Job(title="Baker")
    server.finish = "incomplete"
    with pytest.raises(CutOffAnswerError):
        await model.ainvoke(PROMPT)

    assert all(request.path.endswith("/responses") for request in server.requests)


@pytest.mark.parametrize(("provider", "method"), EVERY_METHOD)
async def test_a_filtered_answer_is_refused_by_every_method(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, provider: str, method: str
) -> None:
    server.finish = "SAFETY" if provider == "google_genai" else "content_filter"
    model = against(monkeypatch, server, provider, LLM_STRUCTURED_OUTPUT_METHOD=method)

    with pytest.raises(InvalidModelAnswerError) as raised:
        await model.ainvoke(PROMPT)

    assert not isinstance(raised.value, CutOffAnswerError)


@pytest.mark.parametrize(("provider", "method"), EVERY_METHOD)
async def test_an_answer_outside_the_schema_is_the_same_failure_everywhere(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, provider: str, method: str
) -> None:
    server.answer = f'{{"title": "{WRITTEN} and more"}}'
    model = against(monkeypatch, server, provider, LLM_STRUCTURED_OUTPUT_METHOD=method)

    with pytest.raises(InvalidModelAnswerError) as raised:
        await model.ainvoke(PROMPT)

    assert WRITTEN not in everything_an_error_carries(raised.value)


REJECTED_BY_GROQ = (
    {"message": "Failed", "code": "tool_use_failed", "failed_generation": WRITTEN},
    {"message": "Failed", "code": "json_validate_failed", "failed_generation": WRITTEN},
    {
        "message": "Invalid tool call generated",
        "type": "invalid_request_error",
        "failed_generation": {
            "reason": "Tool call arguments are not valid JSON",
            "tool_call_id": "call_abc123",
            "attempted_arguments": WRITTEN,
        },
    },
)


@pytest.mark.parametrize("provider", ["groq", "openai"])
@pytest.mark.parametrize("error", REJECTED_BY_GROQ)
async def test_an_answer_rejected_by_groq_is_an_invalid_answer(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    provider: str,
    error: dict[str, object],
) -> None:
    server.status = 400
    server.error = error
    with model_server() as fallback:
        model = against(
            monkeypatch,
            server,
            provider,
            LLM_FALLBACK_MODEL="ollama:llama",
            LLM_FALLBACK_BASE_URL=fallback.url,
        )

        with pytest.raises(InvalidModelAnswerError) as raised:
            await model.ainvoke(PROMPT)

        assert fallback.requests == []
    assert WRITTEN not in everything_an_error_carries(raised.value)


REFUSAL_PATHS = [
    (provider, f"{provider}:family/name:7b", method)
    for provider, method in EVERY_METHOD
    if provider != "ollama"
] + [("openai", "openai:gpt-5.5-pro", method) for method in METHODS]


@pytest.mark.parametrize("path", REFUSAL_PATHS)
async def test_a_refusal_is_an_invalid_answer_on_every_path_that_can_report_one(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, path: tuple[str, str, str]
) -> None:
    provider, name, method = path
    server.answer = f'{{"title": "{WRITTEN}"}}'
    if provider == "anthropic":
        server.finish = "refusal"
    elif provider == "google_genai":
        server.finish = "PROHIBITED_CONTENT"
    else:
        server.refusal = WRITTEN
    with model_server() as fallback:
        model = against(
            monkeypatch,
            server,
            provider,
            LLM_MODEL=name,
            LLM_STRUCTURED_OUTPUT_METHOD=method,
            LLM_FALLBACK_MODEL="ollama:llama",
            LLM_FALLBACK_BASE_URL=fallback.url,
        )

        with pytest.raises(InvalidModelAnswerError) as raised:
            await model.ainvoke(PROMPT)

        assert len(server.requests) == 1
        assert fallback.requests == []
    assert WRITTEN not in everything_an_error_carries(raised.value)


@pytest.mark.parametrize(("provider", "method"), EVERY_METHOD)
async def test_a_schema_with_a_title_of_its_own_is_held_to_the_same_rules(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, provider: str, method: str
) -> None:
    server.tool_name = "JobAnswer"
    with model_server() as fallback:
        settings = configure(
            monkeypatch,
            provider,
            LLM_BASE_URL=server.url,
            LLM_STRUCTURED_OUTPUT_METHOD=method,
            LLM_FALLBACK_MODEL="ollama:llama",
            LLM_FALLBACK_BASE_URL=fallback.url,
        )
        model = structured_model(settings, TitledJob)

        assert await model.ainvoke(PROMPT) == TitledJob(title="Baker")
        server.answer = f'{{"title": "{WRITTEN} and more"}}'
        with pytest.raises(InvalidModelAnswerError):
            await model.ainvoke(PROMPT)

        assert fallback.requests == []


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("status", [400, 401, 500])
async def test_a_provider_failure_never_carries_what_the_provider_said(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, provider: str, status: int
) -> None:
    server.status = status
    server.error = {"message": f"echo of {PROMPT} with {KEY}"}

    with pytest.raises(ModelProviderError, match=f"{provider}.*HTTP {status}") as raised:
        await against(monkeypatch, server, provider).ainvoke(PROMPT)

    carried = everything_an_error_carries(raised.value)
    assert PROMPT not in carried
    assert KEY not in carried


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize(
    ("status", "blamed"),
    [
        (400, True),
        (413, True),
        (422, True),
        (401, False),
        (403, False),
        (404, False),
        (408, False),
        (409, True),
        (500, False),
        (503, False),
        (529, False),
    ],
)
async def test_a_failure_says_whether_the_call_may_be_its_cause(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    provider: str,
    status: int,
    blamed: bool,
) -> None:
    server.status = status

    with pytest.raises(ModelProviderError) as raised:
        await against(monkeypatch, server, provider).ainvoke(PROMPT)

    assert (raised.value.blames_the_call, raised.value.cause) == (blamed, f"HTTP {status}")


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize(
    "silence",
    [("hang_up", 0, 30, "unreachable"), ("reply", 3, 1, "timed_out")],
    ids=["hang up", "too slow"],
)
async def test_a_server_that_does_not_answer_is_not_blamed_on_the_call(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    provider: str,
    silence: tuple[Literal["hang_up", "reply"], float, int, str],
) -> None:
    behaviour, delay, timeout, cause = silence
    server.behaviour = behaviour
    server.delay_seconds = delay
    model = against(monkeypatch, server, provider, LLM_TIMEOUT_SECONDS=str(timeout))

    with pytest.raises(ModelProviderError) as raised:
        await model.ainvoke(PROMPT)

    assert (raised.value.blames_the_call, raised.value.cause) == (False, cause)


def _not_a_list_of_fields(provider: str) -> object:
    call = {"name": "Job", "arguments": "[1]"}
    match provider:
        case "anthropic":
            block = {"type": "tool_use", "id": "t", "name": "Job", "input": [1]}
            usage = {"input_tokens": 1, "output_tokens": 1}
            message = {"id": "m", "type": "message", "role": "assistant", "model": "m"}
            return message | {"content": [block], "stop_reason": "tool_use", "usage": usage}
        case "google_genai":
            part = {"functionCall": {"name": "Job", "args": [1]}}
            return {"candidates": [{"content": {"parts": [part]}, "finishReason": "STOP"}]}
        case "ollama":
            function = {"function": call}
            said = {"role": "assistant", "content": "", "tool_calls": [function]}
            return {"model": "m", "message": said, "done": True, "done_reason": "stop"}
        case _:
            tool_call = {"id": "t", "type": "function", "function": call}
            answer = {"role": "assistant", "content": None, "tool_calls": [tool_call]}
            choice = {"index": 0, "finish_reason": "tool_calls", "message": answer}
            completion = {"id": "c", "object": "chat.completion", "created": 1, "model": "m"}
            return completion | {"choices": [choice]}


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("unreadable", ["arguments", "no choices", "error", "empty"])
async def test_a_200_answer_that_cannot_be_read_is_blamed_on_the_call(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, provider: str, unreadable: str
) -> None:
    bodies: dict[str, object] = {
        "arguments": _not_a_list_of_fields(provider),
        "no choices": {"choices": [], "candidates": [], "content": []},
        "error": {"error": {"message": "Asha Testperson", "code": "odd"}},
        "empty": {},
    }
    server.body = bodies[unreadable]

    with pytest.raises((InvalidModelAnswerError, ModelProviderError)) as raised:
        await against(monkeypatch, server, provider).ainvoke(PROMPT)

    error = raised.value
    assert isinstance(error, InvalidModelAnswerError) or (
        isinstance(error, ModelProviderError) and error.blames_the_call
    )


async def test_an_unforeseen_failure_keeps_its_place_and_not_its_text() -> None:
    with pytest.raises(ModelProviderError) as raised:
        await chain(failing(IndexError("Asha Testperson"))).ainvoke(PROMPT)

    assert raised.value.cause == "IndexError"
    assert raised.value.raised_at is not None
    assert "test_chat_model.py:" in raised.value.raised_at
    assert "Asha" not in raised.value.raised_at


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_a_refused_connection_is_not_blamed_on_the_call(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, provider: str
) -> None:
    model = against(monkeypatch, server, provider, LLM_BASE_URL="http://127.0.0.1:1")

    with pytest.raises(ModelProviderError) as raised:
        await model.ainvoke(PROMPT)

    assert (raised.value.blames_the_call, raised.value.raised_at) == (False, None)


async def test_a_key_that_google_does_not_know_is_not_blamed_on_the_call(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    server.status = 400
    server.error = {
        "message": "API key not valid. Please pass a valid API key.",
        "status": "INVALID_ARGUMENT",
        "details": [
            {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID"}
        ],
    }

    with pytest.raises(RefusedKeyError) as raised:
        await against(monkeypatch, server, "google_genai").ainvoke(PROMPT)

    assert not raised.value.blames_the_call


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("failure", [408, 429, 500, "hang_up"])
async def test_each_provider_retries_a_transient_failure_the_configured_number_of_times(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, provider: str, failure: int | str
) -> None:
    if isinstance(failure, int):
        server.status = failure
    else:
        server.behaviour = "hang_up"
    model = against(monkeypatch, server, provider, LLM_MAX_RETRIES="1")

    with pytest.raises(ModelProviderError):
        async with asyncio.timeout(20):
            await model.ainvoke(PROMPT)

    assert len(server.requests) == 2


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_the_timeout_limits_a_whole_attempt_and_closes_the_connection(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, provider: str
) -> None:
    server.behaviour = "drip"
    model = against(monkeypatch, server, provider, LLM_TIMEOUT_SECONDS="1")
    started = time.monotonic()

    with pytest.raises(ModelProviderError, match="Timeout"):
        await model.ainvoke(PROMPT)

    # The reply drips for over 20 seconds, so this still tells a stopped attempt from a whole one.
    assert time.monotonic() - started < 10
    assert await asyncio.to_thread(server.client_left.wait, 3)


async def test_an_attempt_that_times_out_is_retried_and_then_handed_over(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    server.behaviour = "drip"
    with model_server() as fallback:
        model = against(
            monkeypatch,
            server,
            "groq",
            LLM_TIMEOUT_SECONDS="3",
            LLM_MAX_RETRIES="1",
            LLM_FALLBACK_MODEL="ollama:llama",
            LLM_FALLBACK_BASE_URL=fallback.url,
        )

        assert await model.ainvoke(PROMPT) == Job(title="Baker")

        assert len(server.requests) == 2
        assert len(fallback.requests) == 1


async def test_a_failing_provider_hands_over_to_the_fallback_provider(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    with model_server() as broken:
        broken.status = 401
        model = against(
            monkeypatch,
            broken,
            "groq",
            LLM_FALLBACK_MODEL="ollama:llama",
            LLM_FALLBACK_BASE_URL=server.url,
        )

        assert await model.ainvoke(PROMPT) == Job(title="Baker")

        assert len(broken.requests) == 1
        assert len(server.requests) == 1


async def test_a_compatible_server_needs_no_key_and_never_gets_the_openai_one(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", STRAY)
    monkeypatch.setenv("LLM_MODEL", "openai:local")
    monkeypatch.setenv("LLM_BASE_URL", server.url)

    await structured_model(load_settings(), Job).ainvoke(PROMPT)

    assert server.requests[0].credentials == {"authorization": "Bearer no-key-needed"}


@pytest.mark.parametrize("provider", PROVIDERS)
def test_the_key_is_not_in_any_representation(
    monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    settings = configure(monkeypatch, provider)

    shown = repr(
        (
            settings,
            settings.chat_models(),
            build(settings),
            structured_model(settings, Job),
        )
    )

    assert KEY not in shown
