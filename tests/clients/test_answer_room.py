import os
from collections.abc import Generator

import pytest

from applywell.chains.model_check import answers_correctly
from applywell.chains.resume_facts import resume_facts_chain
from applywell.clients.chat_model import (
    CutOffAnswerError,
    EmptyAnswerError,
    InvalidModelAnswerError,
    ModelProviderError,
    QuotaUsedUpError,
    structured_model,
)
from applywell.config import ConfigurationError, Settings, load_settings
from applywell.schemas.llm import ReasoningEffort, SumAnswer
from tests.clients.model_server import ModelServer, model_server

GPT_OSS = "groq:openai/gpt-oss-120b"
OTHER_MODELS = (
    "groq:family/name",
    "google_genai:family-name",
    "openai:family-name",
    "anthropic:family-name",
    "openrouter:family/name",
    "ollama:family:7b",
)
RESUME = {"resume": "1: Asha Testperson", "nonce": "n1"}
OUT_OF_ROOM = "max completion tokens reached before generating a valid document"
NO_DOCUMENT = "Failed to validate JSON. Please adjust your prompt. See 'failed_generation'."
OUT_OF_ROOM_AT_OPENAI = (
    "Could not finish the message because max_tokens or model output limit was reached. "
    "Please try again with higher max_tokens."
)
MODELS_WITH_AN_EFFORT = (
    "groq:openai/gpt-oss-20b",
    "groq:qwen/qwen3.8-27b",
    "openai:gpt-5.4",
    "anthropic:claude-sonnet-4-6",
    "google_genai:gemini-3.5-flash",
    "openrouter:openai/gpt-oss-120b",
)
MODELS_WITHOUT_AN_EFFORT = (
    *OTHER_MODELS,
    "openai:gpt-4o-mini",
    "anthropic:claude-haiku-4-5",
    "google_genai:gemini-2.5-flash",
)
TOO_LARGE = (
    "Request too large for model `openai/gpt-oss-120b` on tokens per minute (TPM): "
    "Limit 8000, Requested 8588, please reduce your message size and try again."
)


@pytest.fixture(autouse=True)
def environment(required_environment: None) -> Generator[None]:
    before = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture
def server() -> Generator[ModelServer]:
    with model_server() as running:
        running.answer = "{}"
        running.tool_name = "ResumeAnswer"
        yield running


def configure(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, model: str, **variables: str
) -> Settings:
    monkeypatch.setenv("LLM_MODEL", model)
    if not model.startswith("ollama:"):
        monkeypatch.setenv("LLM_API_KEY", "a-key")
    monkeypatch.setenv("LLM_BASE_URL", server.url)
    monkeypatch.setenv("LLM_MAX_RETRIES", "0")
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    return load_settings()


async def sent_reading_a_resume(settings: Settings, server: ModelServer) -> dict[str, object]:
    await resume_facts_chain(settings).ainvoke(RESUME)
    return server.requests[-1].body


def room_and_effort(body: dict[str, object]) -> dict[str, object]:
    """Every parameter, under any provider's name, that sets the room or the effort."""
    names = {
        "max_completion_tokens",
        "max_tokens",
        "max_output_tokens",
        "maxOutputTokens",
        "num_predict",
        "reasoning_effort",
        "reasoning",
        "thinking",
        "thinkingConfig",
        "think",
        "output_config",
    }
    nested = [body.get("generationConfig"), body.get("options")]
    sources = [body, *(source for source in nested if isinstance(source, dict))]
    return {
        name: value
        for source in sources
        for name, value in source.items()
        if name in names and value is not None
    }


async def test_a_resume_is_read_on_groq_at_low_effort_with_room_for_the_answer(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    settings = configure(monkeypatch, server, GPT_OSS)

    body = await sent_reading_a_resume(settings, server)

    assert room_and_effort(body) == {"max_completion_tokens": 4096, "reasoning_effort": "low"}


async def test_a_groq_model_without_an_effort_still_gets_the_room(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    settings = configure(monkeypatch, server, "groq:family/name")

    body = await sent_reading_a_resume(settings, server)

    assert room_and_effort(body) == {"max_completion_tokens": 4096}


@pytest.mark.parametrize("model", OTHER_MODELS[1:])
async def test_the_other_providers_keep_their_own_room_and_get_no_effort(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, model: str
) -> None:
    settings = configure(monkeypatch, server, model)

    sent = room_and_effort(await sent_reading_a_resume(settings, server))

    # Anthropic's API requires a limit, so its class always sends the model's own.
    assert set(sent) == ({"max_tokens"} if model.startswith("anthropic:") else set())


async def test_a_chain_that_asks_for_nothing_sends_neither(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    server.answer = '{"total": 42}'
    settings = configure(monkeypatch, server, GPT_OSS)

    assert await answers_correctly(settings, settings.chat_models()[0])

    assert room_and_effort(server.requests[0].body) == {}


@pytest.mark.parametrize(
    ("model", "parameter"),
    [
        ("groq:family/name", "max_completion_tokens"),
        ("google_genai:family-name", "maxOutputTokens"),
        ("openai:family-name", "max_completion_tokens"),
        ("anthropic:family-name", "max_tokens"),
        ("openrouter:family/name", "max_tokens"),
        ("ollama:family:7b", "num_predict"),
    ],
)
async def test_the_output_setting_wins_for_every_provider(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, model: str, parameter: str
) -> None:
    settings = configure(monkeypatch, server, model, LLM_MAX_OUTPUT_TOKENS="777")

    assert room_and_effort(await sent_reading_a_resume(settings, server)) == {parameter: 777}

    server.answer, server.tool_name = '{"total": 42}', "SumAnswer"
    await structured_model(settings, SumAnswer).ainvoke("Hello")
    assert room_and_effort(server.requests[-1].body) == {parameter: 777}


async def test_the_effort_setting_wins_over_the_chain_and_reaches_every_call(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    settings = configure(monkeypatch, server, GPT_OSS, LLM_REASONING_EFFORT="high")

    body = await sent_reading_a_resume(settings, server)
    server.answer = '{"total": 42}'
    await answers_correctly(settings, settings.chat_models()[0])

    assert body["reasoning_effort"] == "high"
    assert room_and_effort(server.requests[-1].body) == {"reasoning_effort": "high"}


async def test_an_empty_effort_setting_counts_as_unset(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    settings = configure(monkeypatch, server, GPT_OSS, LLM_REASONING_EFFORT="")

    assert (await sent_reading_a_resume(settings, server))["reasoning_effort"] == "low"


def effort_of(body: dict[str, object]) -> object:
    """The effort asked for, in whichever place the provider's API takes it."""
    match body:
        case {"reasoning_effort": str() as effort}:
            return effort
        case {"reasoning": {"effort": effort}}:
            return effort
        case {"output_config": {"effort": effort}}:
            return effort
        case {"generationConfig": {"thinkingConfig": {"thinkingLevel": str() as level}}}:
            return level.lower()
        case {"generationConfig": {"thinkingConfig": {"thinking_level": str() as level}}}:
            return level.lower()
        case _:
            return None


async def effort_sent(settings: Settings, server: ModelServer) -> object:
    server.answer, server.tool_name = '{"total": 42}', "SumAnswer"
    await structured_model(settings, SumAnswer).ainvoke("Hello")
    return effort_of(server.requests[-1].body)


@pytest.mark.parametrize("model", MODELS_WITH_AN_EFFORT)
async def test_the_effort_setting_reaches_every_model_that_takes_it(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, model: str
) -> None:
    settings = configure(monkeypatch, server, model, LLM_REASONING_EFFORT="low")

    assert await effort_sent(settings, server) == "low"


@pytest.mark.parametrize("model", MODELS_WITHOUT_AN_EFFORT)
async def test_the_effort_setting_is_left_out_for_a_model_that_takes_none(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, model: str
) -> None:
    settings = configure(monkeypatch, server, model, LLM_REASONING_EFFORT="low")

    assert await effort_sent(settings, server) is None


@pytest.mark.parametrize(("effort", "sent"), [("low", "low"), ("medium", None)])
async def test_a_level_that_the_model_does_not_list_is_left_out(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    effort: ReasoningEffort,
    sent: str | None,
) -> None:
    model = "google_genai:gemini-3-pro-preview"
    settings = configure(monkeypatch, server, model, LLM_REASONING_EFFORT=effort)

    assert await effort_sent(settings, server) == sent


@pytest.mark.parametrize("model", MODELS_WITH_AN_EFFORT[2:])
async def test_a_chain_asks_only_groq_for_its_own_effort(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, model: str
) -> None:
    server.tool_name = "ResumeAnswer"
    settings = configure(monkeypatch, server, model)

    assert effort_of(await sent_reading_a_resume(settings, server)) is None


async def test_a_fallback_without_an_effort_does_not_keep_it_from_the_first_model(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    with model_server() as fallback:
        settings = configure(
            monkeypatch,
            server,
            GPT_OSS,
            LLM_REASONING_EFFORT="high",
            LLM_FALLBACK_MODEL="ollama:llama",
            LLM_FALLBACK_BASE_URL=fallback.url,
        )
        server.status, fallback.answer = 503, '{"total": 42}'
        fallback.tool_name = "SumAnswer"

        await structured_model(settings, SumAnswer).ainvoke("Hello")

        assert effort_of(server.requests[0].body) == "high"
        assert effort_of(fallback.requests[0].body) is None


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("LLM_MAX_OUTPUT_TOKENS", "0"),
        ("LLM_MAX_OUTPUT_TOKENS", "255"),
        ("LLM_MAX_OUTPUT_TOKENS", "131073"),
        ("LLM_REASONING_EFFORT", "none"),
    ],
)
def test_a_wrong_limit_or_effort_is_named(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, name: str, value: str
) -> None:
    with pytest.raises(ConfigurationError, match=name):
        configure(monkeypatch, server, GPT_OSS, **{name: value})


def rejected(message: str, generation: str | None) -> dict[str, object]:
    error: dict[str, object] = {"message": message, "type": "invalid_request_error"}
    if generation is not None:
        error |= {"code": "json_validate_failed", "failed_generation": generation}
    return error


@pytest.mark.parametrize("method", ["", "json_mode", "function_calling"])
@pytest.mark.parametrize(
    ("model", "error"),
    [
        (GPT_OSS, rejected(OUT_OF_ROOM, "Asha Testperson")),
        (GPT_OSS, rejected(NO_DOCUMENT, OUT_OF_ROOM)),
        ("openai:gpt-5.4", rejected(OUT_OF_ROOM_AT_OPENAI, None)),
    ],
    ids=["groq message", "groq generation", "openai"],
)
async def test_a_refusal_for_lack_of_room_is_named_and_not_asked_again(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    model: str,
    error: dict[str, object],
    method: str,
) -> None:
    server.status, server.error = 400, error
    settings = configure(monkeypatch, server, model, LLM_STRUCTURED_OUTPUT_METHOD=method)

    with pytest.raises(CutOffAnswerError) as raised:
        await resume_facts_chain(settings).ainvoke(RESUME)

    assert "Asha" not in str(raised.value)
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    ("generation", "kind"),
    [
        ('{"skills": [{"names": "max completion tokens reached', InvalidModelAnswerError),
        ("", EmptyAnswerError),
    ],
    ids=["malformed", "empty"],
)
async def test_another_refusal_of_an_answer_is_not_called_cut_off(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    generation: str,
    kind: type[InvalidModelAnswerError],
) -> None:
    server.status, server.error = 400, rejected(NO_DOCUMENT, generation)
    settings = configure(monkeypatch, server, GPT_OSS)

    with pytest.raises(InvalidModelAnswerError) as raised:
        await resume_facts_chain(settings).ainvoke(RESUME)

    assert type(raised.value) is kind
    assert len(server.requests) == 2


@pytest.mark.parametrize("status", [429, 413])
async def test_a_cut_off_answer_is_reported_without_asking_into_a_used_up_allowance(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, status: int
) -> None:
    server.status, server.error = 400, rejected(NO_DOCUMENT, OUT_OF_ROOM)
    server.later_statuses = [status]
    settings = configure(monkeypatch, server, GPT_OSS)

    with pytest.raises(CutOffAnswerError):
        await resume_facts_chain(settings).ainvoke(RESUME)

    assert len(server.requests) == 1


@pytest.mark.parametrize("status", [429, 413])
async def test_a_refused_second_try_does_not_hide_what_the_first_answer_was(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, status: int
) -> None:
    server.answer, server.later_statuses = "not the answer", [status]
    server.error = {"message": TOO_LARGE, "type": "tokens", "code": "rate_limit_exceeded"}
    settings = configure(monkeypatch, server, GPT_OSS)

    with pytest.raises(InvalidModelAnswerError):
        await resume_facts_chain(settings).ainvoke(RESUME)

    assert len(server.requests) == 2


async def test_a_request_too_large_for_the_minute_is_left_to_be_tried_later(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    server.status = 413
    server.error = {"message": TOO_LARGE, "type": "tokens", "code": "rate_limit_exceeded"}
    settings = configure(monkeypatch, server, GPT_OSS, LLM_MAX_RETRIES="2")

    with pytest.raises(ModelProviderError) as raised:
        await resume_facts_chain(settings).ainvoke(RESUME)

    assert not isinstance(raised.value, QuotaUsedUpError)
    assert (raised.value.status_code, raised.value.blames_the_call) == (413, True)
    assert len(server.requests) == 1
