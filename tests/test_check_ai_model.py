import asyncio
import os
import signal
import socket
import sys
from collections.abc import Generator
from dataclasses import dataclass

import pytest

from applywell.clients.chat_model import (
    ModelProviderError,
    QuotaUsedUpError,
    UnreportedFinishError,
    longest_wait_seconds,
)
from applywell.config import Settings, load_settings
from applywell.schemas.llm import Provider
from applywell.services.model_check import check
from tests.clients.model_server import ModelServer, model_server
from tests.conftest import eventually

KEY = "sk-very-secret-model-key"
ECHO = "provider-error-text"
ASKED = "Add 17 and 25"
RIGHT = '{"total": 42}'
PROVIDERS = ("groq", "google_genai", "openai", "anthropic", "openrouter", "ollama")


def configure(
    monkeypatch: pytest.MonkeyPatch, provider: str, url: str | None, prefix: str = "LLM"
) -> None:
    monkeypatch.setenv(f"{prefix}_MODEL", f"{provider}:small-model")
    if url is not None:
        monkeypatch.setenv(f"{prefix}_BASE_URL", url)
    if provider != "ollama":
        monkeypatch.setenv(f"{prefix}_API_KEY", KEY)


def quick_settings(monkeypatch: pytest.MonkeyPatch, timeout_seconds: int = 5) -> Settings:
    monkeypatch.setenv("LLM_MAX_RETRIES", "0")
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", str(timeout_seconds))
    return load_settings()


def answering(server: ModelServer) -> ModelServer:
    server.answer = RIGHT
    server.tool_name = "SumAnswer"
    return server


@dataclass
class Outcome:
    status: int
    output: str
    errors: str


async def outcome(settings: Settings, capsys: pytest.CaptureFixture[str]) -> Outcome:
    status = await check(settings)
    captured = capsys.readouterr()
    for hidden in (KEY, ECHO, ASKED, "Traceback"):
        assert hidden not in captured.out + captured.err
    return Outcome(status, captured.out, captured.err)


@pytest.fixture(autouse=True)
def environment(required_environment: None) -> Generator[None]:
    before = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture
def server() -> Generator[ModelServer]:
    with model_server() as running:
        yield answering(running)


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_a_working_model_is_named_after_a_single_request(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    capsys: pytest.CaptureFixture[str],
    provider: str,
) -> None:
    configure(monkeypatch, provider, server.url)

    result = await outcome(load_settings(), capsys)

    assert (result.status, result.errors) == (0, "")
    assert result.output == (
        f"Asking the main model (LLM_MODEL={provider}:small-model) one small question. "
        "Please wait; this takes about 185 seconds at most.\n"
        f"The main model works: {provider}:small-model answered correctly.\n"
    )
    assert len(server.requests) == 1


@pytest.mark.parametrize("broken", [None, "main", "fallback", "both"])
async def test_each_model_is_asked_and_reported_on_its_own(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    capsys: pytest.CaptureFixture[str],
    broken: str | None,
) -> None:
    with model_server() as second:
        answering(second)
        if broken in ("main", "both"):
            server.status = 500
        if broken in ("fallback", "both"):
            second.status = 401
        configure(monkeypatch, "groq", server.url)
        configure(monkeypatch, "openai", second.url, "LLM_FALLBACK")

        result = await outcome(quick_settings(monkeypatch), capsys)

        assert (len(server.requests), len(second.requests)) == (1, 1)
    assert result.status == (0 if broken is None else 1)
    assert ("The main model works: groq:" in result.output) is (broken in (None, "fallback"))
    assert ("The fallback model works: openai:" in result.output) is (broken in (None, "main"))
    assert ("The main model does not work." in result.errors) is (broken in ("main", "both"))
    assert ("LLM_FALLBACK_API_KEY" in result.errors) is (broken in ("fallback", "both"))


@pytest.mark.parametrize("works", [True, False])
async def test_the_vision_model_is_asked_too(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    capsys: pytest.CaptureFixture[str],
    works: bool,
) -> None:
    with model_server() as vision:
        answering(vision)
        if not works:
            vision.status = 400
        configure(monkeypatch, "groq", server.url)
        configure(monkeypatch, "openai", vision.url, "LLM_VISION")

        result = await outcome(quick_settings(monkeypatch), capsys)

        assert (len(server.requests), len(vision.requests)) == (1, 1)
    assert "The main model works: groq:" in result.output
    assert ("The vision model works: openai:" in result.output) is works
    assert ("set LLM_VISION_STRUCTURED_OUTPUT_METHOD to" in result.errors) is not works
    assert result.status == (0 if works else 1)


REFUSALS = {
    400: "Its provider refused the request (HTTP 400). Check LLM_MODEL",
    401: "Its provider refused the key. Check that LLM_API_KEY is right",
    402: "Its provider says a limit is reached",
    403: "Its provider refused the key. Check that LLM_API_KEY is right",
    404: "Its server does not know that model. Check the name after the colon in LLM_MODEL.",
    408: "Its server did not answer in time. Try again later",
    429: "Its provider says a limit is reached",
    500: "Its provider has a fault of its own (HTTP 500)",
    503: "Its provider has a fault of its own (HTTP 503)",
}


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("status", REFUSALS)
async def test_every_refusal_has_its_own_advice(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    capsys: pytest.CaptureFixture[str],
    provider: str,
    status: int,
) -> None:
    server.status = status
    server.error = {"message": f"{ECHO} {KEY} {ASKED}"}
    configure(monkeypatch, provider, server.url)

    result = await outcome(quick_settings(monkeypatch), capsys)

    assert ("LLM_API_KEY" in result.errors) is (
        provider != "ollama" and status in (400, 401, 402, 403, 429)
    )
    expected = REFUSALS[status]
    if provider == "ollama" and status in (401, 403):
        expected = f"Its server refused the request (HTTP {status}). Check LLM_BASE_URL."
    assert result.status == 1
    assert expected in result.errors
    assert result.errors.count("\n") == 1


@pytest.mark.parametrize(
    ("provider", "hint"),
    [
        ("ollama", "Ollama must download a model first: ollama pull small-model"),
        ("openai", "Also check the address in LLM_BASE_URL (it usually ends in /v1)."),
        ("groq", "Also check the address in LLM_BASE_URL."),
    ],
)
async def test_an_unknown_model_gets_a_hint_about_its_server(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    capsys: pytest.CaptureFixture[str],
    provider: str,
    hint: str,
) -> None:
    server.status = 404
    configure(monkeypatch, provider, server.url)

    assert hint in (await outcome(quick_settings(monkeypatch), capsys)).errors


UNKNOWN_MODEL = (
    "The main model does not work. Its server does not know that model. Check the name after "
    "the colon in LLM_MODEL."
)
DOWNLOAD_IT = " Ollama must download a model first: ollama pull small-model"


@pytest.mark.parametrize(
    "case",
    [
        ("groq", None, ""),
        ("ollama", None, DOWNLOAD_IT),
        (
            "ollama",
            "http://my-machine:11434",
            " Also check the address in LLM_BASE_URL." + DOWNLOAD_IT,
        ),
    ],
)
async def test_an_unknown_model_only_mentions_an_address_that_was_set(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: tuple[str, str | None, str],
) -> None:
    provider, address, advice = case
    configure(monkeypatch, provider, address)
    failing_with(monkeypatch, ModelProviderError(Provider(provider), "OddError", 404, None))

    result = await outcome(load_settings(), capsys)

    assert result.errors == f"{UNKNOWN_MODEL}{advice}\n"


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("behaviour", ["refused", "hang_up", "drip"])
async def test_a_server_that_cannot_be_reached_or_is_too_slow_is_said_so(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    capsys: pytest.CaptureFixture[str],
    provider: str,
    behaviour: str,
) -> None:
    url = server.url
    if behaviour == "refused":
        url = "http://127.0.0.1:1"
    elif behaviour == "hang_up":
        server.behaviour = "hang_up"
    else:
        server.behaviour = "drip"
    configure(monkeypatch, provider, url)
    # Only the drip is sure to run out of time; the others must have time to fail as they do.
    timeout_seconds = 1 if behaviour == "drip" else 5

    result = await outcome(quick_settings(monkeypatch, timeout_seconds), capsys)

    assert result.status == 1
    if behaviour == "drip":
        assert "Its server did not answer within 1 seconds." in result.errors
        assert "raise LLM_TIMEOUT_SECONDS. Check LLM_BASE_URL too." in result.errors
    else:
        assert "Its server could not be reached." in result.errors
        assert "that LLM_BASE_URL is right" in result.errors
        assert 'see the Ollama note under "AI model" in README.md' in result.errors


@pytest.mark.parametrize(
    "case",
    [
        ("groq", None, None, "function_calling, json_mode or json_schema"),
        ("groq", "json_schema", None, "function_calling or json_mode"),
        ("anthropic", None, None, "function_calling or json_schema"),
        ("groq", None, "anthropic", "function_calling or json_schema"),
        ("groq", "function_calling", "openrouter", "json_schema"),
    ],
)
async def test_an_answer_outside_the_schema_suggests_only_methods_that_could_be_used(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    capsys: pytest.CaptureFixture[str],
    case: tuple[str, str | None, str | None, str],
) -> None:
    provider, method, fallback, methods = case
    server.answer = '{"total": "many"}'
    configure(monkeypatch, provider, server.url)
    if method:
        monkeypatch.setenv("LLM_STRUCTURED_OUTPUT_METHOD", method)
    if fallback:
        configure(monkeypatch, fallback, server.url, "LLM_FALLBACK")

    result = await outcome(quick_settings(monkeypatch), capsys)

    assert result.status == 1
    assert (
        f"Set LLM_STRUCTURED_OUTPUT_METHOD to {methods}, or use another model in LLM_MODEL."
        in result.errors
    )


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_a_well_formed_but_wrong_answer_fails(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    capsys: pytest.CaptureFixture[str],
    provider: str,
) -> None:
    server.answer = '{"total": 41}'
    configure(monkeypatch, provider, server.url)

    result = await outcome(quick_settings(monkeypatch), capsys)

    assert result.status == 1
    assert result.errors == (
        "The main model does not work. It answered a simple sum wrongly. "
        "Use another model in LLM_MODEL.\n"
    )


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_a_server_that_leaves_out_the_finish_reason_is_told_apart(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    capsys: pytest.CaptureFixture[str],
    provider: str,
) -> None:
    server.finish = None
    configure(monkeypatch, provider, server.url)

    result = await outcome(quick_settings(monkeypatch), capsys)

    assert result.status == 1
    assert result.errors == (
        "The main model does not work. Its server does not say whether an answer is complete, "
        "so Applywell refuses every answer from it. Use another server in LLM_BASE_URL or "
        "another model in LLM_MODEL.\n"
    )


@pytest.mark.parametrize("method", ["function_calling", "json_schema", "json_mode"])
async def test_the_prompt_serves_every_method(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    capsys: pytest.CaptureFixture[str],
    method: str,
) -> None:
    configure(monkeypatch, "groq", server.url)
    monkeypatch.setenv("LLM_STRUCTURED_OUTPUT_METHOD", method)

    assert (await outcome(load_settings(), capsys)).status == 0


def failing_with(monkeypatch: pytest.MonkeyPatch, failure: Exception) -> None:
    async def fail(*_: object) -> bool:
        raise failure

    monkeypatch.setattr("applywell.services.model_check.answers_correctly", fail)


HOSTED = "LLM_MODEL and LLM_API_KEY"
OLLAMA = "LLM_MODEL and LLM_BASE_URL"


@pytest.mark.parametrize(("provider", "names"), [("groq", HOSTED), ("ollama", OLLAMA)])
@pytest.mark.parametrize(
    "case",
    [
        (None, "The call failed (OddError). Check {names}."),
        (
            200,
            "Its provider did not send a usable answer. Try again later. If it keeps happening, "
            "check {names}.",
        ),
        (
            422,
            "Its provider refused the request (HTTP 422). Check {names}. If they are right, set "
            "LLM_STRUCTURED_OUTPUT_METHOD to function_calling, json_mode or json_schema, or use "
            "another model.",
        ),
    ],
)
async def test_only_the_variables_that_apply_are_named(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    provider: str,
    names: str,
    case: tuple[int | None, str],
) -> None:
    status, sentence = case
    configure(monkeypatch, provider, None)
    failing_with(monkeypatch, ModelProviderError(Provider(provider), "OddError", status, None))

    result = await outcome(load_settings(), capsys)

    expected = sentence.format(names=names, either=names.replace(" and ", " or "))
    assert result.errors == f"The main model does not work. {expected}\n"


@pytest.mark.parametrize(
    ("wait", "when"),
    [
        (None, "later"),
        (0, "later"),
        (20, "in about a minute"),
        (432, "in about 8 minutes"),
        (7_300, "in about 2 hours"),
        (10_500, "in about 3 hours"),
        (86_400, "in about 24 hours"),
    ],
)
async def test_a_used_up_quota_says_when_to_try_again(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    wait: float | None,
    when: str,
) -> None:
    configure(monkeypatch, "groq", None)
    failing_with(monkeypatch, QuotaUsedUpError(Provider.GROQ, "OddError", 429, wait))

    result = await outcome(load_settings(), capsys)

    assert result.errors == (
        "The main model does not work. Its provider says a limit is reached: your plan's requests "
        f"or tokens are used up for now. Try again {when}, or change LLM_MODEL or LLM_API_KEY.\n"
    )


async def test_an_account_without_credit_is_not_told_to_wait(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    capsys: pytest.CaptureFixture[str],
) -> None:
    server.status = 429
    server.error = {"code": "insufficient_quota", "message": ECHO}
    configure(monkeypatch, "openai", server.url)

    result = await outcome(quick_settings(monkeypatch), capsys)

    assert result.errors == (
        "The main model does not work. Its provider says a limit is reached: the account has no "
        "credit left or has hit a spending limit, so waiting will not help. Add credit or raise "
        "the limit with the provider, or change LLM_MODEL, LLM_API_KEY or LLM_BASE_URL.\n"
    )


@pytest.mark.parametrize(
    "case",
    [
        ("groq", 400, {"code": "blocked_api_access"}),
        ("openrouter", 403, {"metadata": {"limit_source": "openrouter_key_limit"}}),
    ],
)
async def test_a_spent_budget_is_not_blamed_on_the_key_or_the_request(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    capsys: pytest.CaptureFixture[str],
    case: tuple[str, int, dict[str, object]],
) -> None:
    provider, status, error = case
    server.status = status
    server.error = error | {"message": ECHO}
    configure(monkeypatch, provider, server.url)

    result = await outcome(quick_settings(monkeypatch), capsys)

    assert result.errors == (
        "The main model does not work. Its provider says a limit is reached: the account has no "
        "credit left or has hit a spending limit, so waiting will not help. Add credit or raise "
        "the limit with the provider, or change LLM_MODEL, LLM_API_KEY or LLM_BASE_URL.\n"
    )


@pytest.mark.parametrize("status", [301, 405])
async def test_a_wrong_server_address_is_named(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    capsys: pytest.CaptureFixture[str],
    status: int,
) -> None:
    server.status = status
    configure(monkeypatch, "openai", server.url)

    result = await outcome(quick_settings(monkeypatch), capsys)

    assert result.status == 1
    assert "LLM_MODEL, LLM_API_KEY and LLM_BASE_URL." in result.errors


@pytest.mark.parametrize("body", [{"error": {"code": 429, "message": ECHO}}, {}])
async def test_an_openrouter_failure_inside_a_successful_reply_is_not_called_a_refusal(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    capsys: pytest.CaptureFixture[str],
    body: object,
) -> None:
    server.body = body
    configure(monkeypatch, "openrouter", server.url)

    result = await outcome(quick_settings(monkeypatch), capsys)

    assert result.status == 1
    assert "Its provider did not send a usable answer. Try again later." in result.errors
    assert "200" not in result.errors


async def test_a_compatible_server_that_wants_a_key_says_to_set_one(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    capsys: pytest.CaptureFixture[str],
) -> None:
    server.status = 401
    monkeypatch.setenv("LLM_MODEL", "openai:small-model")
    monkeypatch.setenv("LLM_BASE_URL", server.url)

    result = await outcome(quick_settings(monkeypatch), capsys)

    assert result.errors == (
        "The main model does not work. Its server needs a key. Set LLM_API_KEY.\n"
    )


def through_proxy(monkeypatch: pytest.MonkeyPatch, address: str) -> None:
    for name in ("NO_PROXY", "no_proxy", "ALL_PROXY", "all_proxy", "http_proxy", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTP_PROXY", address)
    monkeypatch.setenv("HTTPS_PROXY", address)


HOSTED_PROVIDERS = tuple(provider for provider in PROVIDERS if provider != "ollama")


@pytest.mark.parametrize("provider", HOSTED_PROVIDERS)
async def test_a_hosted_provider_that_cannot_be_reached_points_at_the_connection(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], provider: str
) -> None:
    through_proxy(monkeypatch, "http://127.0.0.1:1")
    configure(monkeypatch, provider, None)

    result = await outcome(quick_settings(monkeypatch), capsys)

    assert result.errors == (
        "The main model does not work. Its provider could not be reached. Check your internet "
        "connection and try again, or use another provider in LLM_MODEL.\n"
    )


async def test_ollama_without_an_address_is_still_a_server_of_your_own(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    through_proxy(monkeypatch, "http://127.0.0.1:1")
    configure(monkeypatch, "ollama", None)

    result = await outcome(quick_settings(monkeypatch), capsys)

    assert "Its server could not be reached." in result.errors
    assert "that LLM_BASE_URL is right" in result.errors


@pytest.mark.parametrize("provider", HOSTED_PROVIDERS)
async def test_a_hosted_provider_that_is_too_slow_gets_no_address_hint(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], provider: str
) -> None:
    with socket.create_server(("127.0.0.1", 0)) as silent:
        through_proxy(monkeypatch, f"http://127.0.0.1:{silent.getsockname()[1]}")
        configure(monkeypatch, provider, None)

        result = await outcome(quick_settings(monkeypatch, timeout_seconds=1), capsys)

    assert result.errors == (
        "The main model does not work. Its server did not answer within 1 seconds. Try again "
        "later, or raise LLM_TIMEOUT_SECONDS.\n"
    )


async def test_a_hosted_provider_without_a_finish_reason_gets_no_address_advice(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    configure(monkeypatch, "groq", None)
    failing_with(monkeypatch, UnreportedFinishError())

    result = await outcome(load_settings(), capsys)

    assert result.errors == (
        "The main model does not work. Its server does not say whether an answer is complete, "
        "so Applywell refuses every answer from it. Use another model in LLM_MODEL.\n"
    )


@pytest.mark.parametrize(("retries", "seconds"), [(0, 60), (1, 122), (2, 185), (3, 250)])
def test_the_longest_wait_covers_every_attempt_and_pause(retries: int, seconds: int) -> None:
    assert longest_wait_seconds(retries, 60) == seconds


async def start_command() -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "applywell.check_ai_model",
        env=os.environ | {"LOG_LEVEL": "DEBUG"},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )


async def run_command() -> Outcome:
    process = await start_command()
    async with asyncio.timeout(30):
        output, errors = await process.communicate()
    assert process.returncode is not None
    return Outcome(process.returncode, output.decode(), errors.decode())


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("status", [200, 401])
async def test_the_command_prints_only_its_own_sentences_at_every_log_level(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, provider: str, status: int
) -> None:
    server.status = status
    server.error = {"message": f"{ECHO} {KEY} {ASKED}"}
    configure(monkeypatch, provider, server.url)

    result = await run_command()

    assert result.status == (0 if status == 200 else 1)
    assert result.output.count("\n") == (2 if status == 200 else 1)
    assert result.errors.count("\n") == (0 if status == 200 else 1)
    for hidden in (KEY, ECHO, ASKED, "Traceback"):
        assert hidden not in result.output + result.errors


@pytest.mark.parametrize(
    ("variables", "sentence"),
    [
        ({}, "No AI model is set up. Set LLM_MODEL to provider:model"),
        ({"LLM_MODEL": "groq:small-model"}, "LLM_API_KEY is required for groq"),
    ],
)
async def test_the_command_without_a_usable_model_says_what_to_set(
    monkeypatch: pytest.MonkeyPatch, variables: dict[str, str], sentence: str
) -> None:
    for name, value in variables.items():
        monkeypatch.setenv(name, value)

    result = await run_command()

    assert (result.status, result.output) == (1, "")
    assert sentence in result.errors
    assert "Traceback" not in result.errors


async def test_ctrl_c_stops_the_command_with_one_sentence(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    server.behaviour = "drip"
    configure(monkeypatch, "groq", server.url)
    process = await start_command()

    async def asked() -> bool:
        return bool(server.requests)

    await eventually(asked)
    async with asyncio.timeout(30):
        process.send_signal(signal.SIGINT)
        _, errors = await process.communicate()

    assert process.returncode == 130
    assert errors.decode() == "\nThe check was stopped before it finished.\n"
