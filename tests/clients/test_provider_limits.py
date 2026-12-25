import asyncio
import logging
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import httpx2
import pytest
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.runnables import Runnable

from applywell.clients.chat_model import (
    AccountLimitError,
    InvalidModelAnswerError,
    ModelProviderError,
    QuotaUsedUpError,
    structured_model,
)
from applywell.clients.provider_limits import LONGEST_WAIT_SECONDS, ProviderLimit, provider_limit
from applywell.config import load_settings
from applywell.schemas.llm import Provider
from tests.clients.model_server import ModelServer, model_server
from tests.clients.test_chat_model import (
    PROVIDERS,
    Job,
    answering,
    chain,
    everything_an_error_carries,
    failing,
)

PROMPT = "the private words of the person"
THEIR_WORDS = "org_01hsecret has used 6000 of 6000 tokens"
RETRY_INFO = "type.googleapis.com/google.rpc.RetryInfo"


class Refused(Exception):
    def __init__(
        self,
        status_code: int,
        *,
        headers: list[tuple[str, str]] | None = None,
        body: object = None,
    ) -> None:
        super().__init__(THEIR_WORDS)
        self.status_code = status_code
        self.body = body
        self.response = httpx.Response(status_code, headers=headers)


def limited(wait: str | None = None) -> Refused:
    return Refused(429, headers=[] if wait is None else [("retry-after", wait)])


def limit_of(
    error: Exception, provider: Provider = Provider.GROQ, status: int = 429
) -> ProviderLimit | None:
    return provider_limit(provider, status, error)


def a_date(from_now: timedelta) -> str:
    return format_datetime(datetime.now(UTC) + from_now, usegmt=True)


@pytest.fixture(autouse=True)
def no_pauses(monkeypatch: pytest.MonkeyPatch, required_environment: None) -> None:
    async def pause(_seconds: float) -> None:
        pass

    monkeypatch.setattr(asyncio, "sleep", pause)


@pytest.fixture
def server() -> Generator[ModelServer]:
    with model_server() as running:
        running.status = 429
        yield running


def against(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, provider: str
) -> Runnable[LanguageModelInput, Job]:
    monkeypatch.setenv("LLM_MODEL", f"{provider}:small-model")
    if provider != "ollama":
        monkeypatch.setenv("LLM_API_KEY", "a-key")
    monkeypatch.setenv("LLM_BASE_URL", server.url)
    return structured_model(load_settings(), Job)


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        ("30", 30),
        ("7.5", 7.5),
        ("0", 0),
        (" 12 ", 12),
        ("172800", LONGEST_WAIT_SECONDS),
        ("20, 40", 40),
        ("-1, 40", 40),
        ("", None),
        ("-1", None),
        ("NaN", None),
        ("inf", None),
        ("1e300", None),
        ("soon", None),
        ("Tue, 99 Foo 2026", None),
    ],
)
def test_a_stated_wait_is_validated_and_capped(value: str, seconds: float | None) -> None:
    assert limit_of(limited(value)) == ProviderLimit(refills=True, wait_seconds=seconds)


@pytest.mark.parametrize(
    ("from_now", "seconds"),
    [
        (timedelta(minutes=10), 600),
        (timedelta(days=5), LONGEST_WAIT_SECONDS),
        (timedelta(days=400), None),
        (timedelta(minutes=-10), None),
    ],
)
def test_a_wait_given_as_a_date_is_counted_from_now(
    from_now: timedelta, seconds: float | None
) -> None:
    limit = limit_of(limited(a_date(from_now)))

    assert limit is not None
    assert limit.wait_seconds == (None if seconds is None else pytest.approx(seconds, abs=5))


@pytest.mark.parametrize(
    ("headers", "seconds"),
    [
        ([("retry-after", "5"), ("retry-after", "50")], 50),
        ([("retry-after-ms", "1500")], 1.5),
        ([("retry-after-ms", "1500"), ("retry-after", "2")], 2),
        ([("retry-after-ms", "nan"), ("retry-after", "2")], 2),
        ([("x-ratelimit-reset", "99999999999999")], None),
    ],
)
def test_the_longest_believable_wait_of_several_counts(
    headers: list[tuple[str, str]], seconds: float | None
) -> None:
    assert limit_of(Refused(429, headers=headers)) == ProviderLimit(True, seconds)


def test_a_wait_is_found_on_a_wrapped_cause_and_on_a_suppressed_context() -> None:
    wrapped = RuntimeError(THEIR_WORDS)
    wrapped.__cause__ = limited("40")
    suppressed = RuntimeError(THEIR_WORDS)
    suppressed.__context__ = limited("50")
    suppressed.__suppress_context__ = True

    assert limit_of(wrapped) == ProviderLimit(True, 40)
    assert limit_of(suppressed) == ProviderLimit(True, 50)


def test_a_date_without_a_time_zone_is_read_as_utc() -> None:
    later = datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=10)
    value = format_datetime(later)

    limit = limit_of(limited(value))

    assert value.endswith("-0000")
    assert limit is not None
    assert limit.wait_seconds == pytest.approx(600, abs=5)


def test_reported_headers_that_are_not_ascii_are_left_out() -> None:
    body = {"error": {"metadata": {"headers": {"X-RateLimit-Reset": "bient\u00f4t"}}}}
    error = Refused(429, headers=[("retry-after", "40")], body=body)

    assert limit_of(error, Provider.OPENROUTER) == ProviderLimit(True, 40)


def test_the_responses_of_the_newer_http_library_are_read_too() -> None:
    error = RuntimeError(THEIR_WORDS)
    vars(error)["response"] = httpx2.Response(429, headers={"retry-after": "40"})

    assert limit_of(error) == ProviderLimit(True, 40)


@pytest.mark.parametrize("status", [400, 408, 413, 498, 500, 503, 529])
def test_other_statuses_report_no_limit(status: int) -> None:
    assert limit_of(Refused(status, headers=[("retry-after", "60")]), status=status) is None


@pytest.mark.parametrize(
    "body",
    [
        {"code": "insufficient_quota", "type": "insufficient_quota"},
        {"type": "insufficient_quota", "code": None},
        {"code": "credit_balance_exhausted"},
        {"code": "project_spend_limit_exceeded"},
        {"error": {"type": "rate_limit_error", "details": {"error_code": "billing_not_active"}}},
        {"error": {"details": {"error_code": "enforced_spend_limit_reached"}}},
    ],
)
def test_a_limit_that_only_the_owner_can_lift_does_not_refill(body: object) -> None:
    error = Refused(429, headers=[("retry-after", "60")], body=body)

    assert limit_of(error) == ProviderLimit(refills=False, wait_seconds=None)


@pytest.mark.parametrize(
    "body",
    [None, "not json", [1], {"error": "text"}, {"code": {"a": 1}}, {"code": "rate_limit_exceeded"}],
)
def test_a_body_that_says_nothing_certain_leaves_a_quota_that_refills(body: object) -> None:
    assert limit_of(Refused(429, body=body)) == ProviderLimit(True)


@pytest.mark.parametrize(
    ("source", "wait", "refills"),
    [
        ("openrouter_in_flight_budget", "60", True),
        ("openrouter_in_flight_budget", None, False),
        ("openrouter_credits", "60", False),
        ("openrouter_key_limit", None, False),
        (None, "60", False),
    ],
)
def test_payment_required_refills_only_for_the_budget_of_requests_in_flight(
    source: str | None, wait: str | None, refills: bool
) -> None:
    body = {"error": {"code": 402, "metadata": {"limit_source": source}}}
    headers = [] if wait is None else [("Retry-After", wait)]
    error = Refused(402, headers=headers, body=body)

    limit = limit_of(error, Provider.OPENROUTER, 402)

    assert limit == ProviderLimit(refills, 60 if refills else None)
    assert limit_of(error, Provider.OPENAI, 402) == ProviderLimit(refills=False)


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("form", ["seconds", "date"])
async def test_each_provider_passes_on_a_long_wait_without_trying_again(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    caplog: pytest.LogCaptureFixture,
    provider: str,
    form: str,
) -> None:
    value = "600" if form == "seconds" else a_date(timedelta(minutes=10))
    server.headers = [("Retry-After", value)]
    server.error = {"message": f"{THEIR_WORDS} {PROMPT}"}
    caplog.set_level(logging.DEBUG)

    with pytest.raises(QuotaUsedUpError) as raised:
        await against(monkeypatch, server, provider).ainvoke(PROMPT)

    error = raised.value
    assert error.wait_seconds == pytest.approx(600, abs=5)
    assert (error.provider, error.status_code) == (provider, 429)
    assert len(server.requests) == 1
    for text in (everything_an_error_carries(error), str(vars(error)), caplog.text):
        assert THEIR_WORDS not in text
        assert PROMPT not in text


@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize(("wait", "attempts"), [(None, 3), ("3", 3), ("4", 1), ("-4", 3)])
async def test_each_provider_is_retried_only_while_the_retries_reach_the_wait(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    provider: str,
    wait: str | None,
    attempts: int,
) -> None:
    server.headers = [] if wait is None else [("Retry-After", wait)]

    with pytest.raises(QuotaUsedUpError) as raised:
        await against(monkeypatch, server, provider).ainvoke(PROMPT)

    assert len(server.requests) == attempts
    assert raised.value.wait_seconds == (None if wait in (None, "-4") else float(wait))


@pytest.mark.parametrize(
    ("delay", "seconds"),
    [("36s", 36), ("36.5s", 36.5), ("36", None), ("-3s", None), ("NaNs", None), (36, None)],
)
async def test_gemini_states_the_wait_in_the_details_of_its_error(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    delay: object,
    seconds: float | None,
) -> None:
    server.error = {
        "status": "RESOURCE_EXHAUSTED",
        "details": [
            {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": []},
            {"@type": RETRY_INFO, "retryDelay": delay},
        ],
    }

    with pytest.raises(QuotaUsedUpError) as raised:
        await against(monkeypatch, server, "google_genai").ainvoke(PROMPT)

    assert raised.value.wait_seconds == seconds
    assert len(server.requests) == (3 if seconds is None else 1)


@pytest.mark.parametrize("where", ["headers", "body"])
async def test_openrouter_states_when_its_own_limit_starts_again(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, where: str
) -> None:
    reset = str(int((datetime.now(UTC) + timedelta(hours=2)).timestamp() * 1000))
    if where == "headers":
        server.headers = [("X-RateLimit-Reset", reset)]
    else:
        server.error = {
            "message": "Rate limit exceeded",
            "metadata": {"headers": {"X-RateLimit-Reset": reset}},
        }

    with pytest.raises(QuotaUsedUpError) as raised:
        await against(monkeypatch, server, "openrouter").ainvoke(PROMPT)

    assert raised.value.wait_seconds == pytest.approx(7200, abs=5)
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    ("provider", "status", "error"),
    [
        ("openai", 429, {"code": "insufficient_quota", "type": "insufficient_quota"}),
        ("anthropic", 429, {"details": {"error_code": "enforced_spend_limit_reached"}}),
        ("anthropic", 402, {"type": "billing_error"}),
        ("openrouter", 402, {"metadata": {"limit_source": "openrouter_credits"}}),
    ],
)
async def test_an_account_with_no_credit_is_asked_once_and_not_called_a_quota(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    provider: str,
    status: int,
    error: dict[str, object],
) -> None:
    server.status = status
    server.error = error | {"message": THEIR_WORDS}

    with pytest.raises(AccountLimitError) as raised:
        await against(monkeypatch, server, provider).ainvoke(PROMPT)

    assert len(server.requests) == 1
    assert (raised.value.provider, raised.value.status_code) == (provider, status)
    assert THEIR_WORDS not in everything_an_error_carries(raised.value)


async def test_openrouter_waits_for_the_budget_of_requests_in_flight(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer
) -> None:
    server.status = 402
    server.error = {
        "message": "busy",
        "metadata": {"limit_source": "openrouter_in_flight_budget"},
    }
    server.headers = [("Retry-After", "2")]

    with pytest.raises(QuotaUsedUpError) as raised:
        await against(monkeypatch, server, "openrouter").ainvoke(PROMPT)

    assert raised.value.wait_seconds == 2
    assert len(server.requests) == 3


@pytest.mark.parametrize(
    ("provider", "status", "error"),
    [
        ("groq", 400, {"code": "blocked_api_access"}),
        ("openrouter", 403, {"metadata": {"limit_source": "openrouter_key_limit"}}),
        ("openrouter", 403, {"metadata": {"limit_source": "openrouter_workspace_budget"}}),
        ("openrouter", 403, {"metadata": {"limit_source": "openrouter_guardrail_budget"}}),
    ],
)
async def test_a_spent_budget_is_told_apart_from_a_bad_request_and_a_wrong_key(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    provider: str,
    status: int,
    error: dict[str, object],
) -> None:
    server.status = status
    server.error = error | {"message": THEIR_WORDS}

    with pytest.raises(AccountLimitError) as raised:
        await against(monkeypatch, server, provider).ainvoke(PROMPT)

    assert len(server.requests) == 1
    assert raised.value.status_code == status
    assert THEIR_WORDS not in everything_an_error_carries(raised.value)


@pytest.mark.parametrize(
    ("provider", "status", "error"),
    [
        ("groq", 400, {"code": "invalid_request_error"}),
        ("openrouter", 403, {"metadata": {"limit_source": {"unexpected": "shape"}}}),
        ("openrouter", 403, {"message": "forbidden"}),
    ],
)
async def test_a_bad_request_and_a_refused_key_without_those_codes_stay_as_they_were(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    provider: str,
    status: int,
    error: dict[str, object],
) -> None:
    server.status = status
    server.error = error

    with pytest.raises(ModelProviderError) as raised:
        await against(monkeypatch, server, provider).ainvoke(PROMPT)

    assert type(raised.value) is ModelProviderError
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    ("provider", "expected", "attempts"),
    [("openrouter", ModelProviderError, 1), ("groq", QuotaUsedUpError, 3)],
)
async def test_openrouter_saying_not_to_retry_is_not_a_quota_that_refills(
    monkeypatch: pytest.MonkeyPatch,
    server: ModelServer,
    provider: str,
    expected: type[ModelProviderError],
    attempts: int,
) -> None:
    server.headers = [("X-Should-Retry", "false")]

    with pytest.raises(ModelProviderError) as raised:
        await against(monkeypatch, server, provider).ainvoke(PROMPT)

    assert type(raised.value) is expected
    assert len(server.requests) == attempts


@pytest.mark.parametrize(("status", "attempts"), [(413, 1), (503, 3)])
async def test_a_request_too_large_and_an_overload_are_handled_as_before(
    monkeypatch: pytest.MonkeyPatch, server: ModelServer, status: int, attempts: int
) -> None:
    server.status = status
    server.headers = [("Retry-After", "600")]
    server.error = {"code": "rate_limit_exceeded", "type": "tokens"}

    with pytest.raises(ModelProviderError) as raised:
        await against(monkeypatch, server, "groq").ainvoke(PROMPT)

    assert type(raised.value) is ModelProviderError
    assert len(server.requests) == attempts


def no_credit() -> Refused:
    return Refused(429, body={"code": "insufficient_quota"})


def wrong_key() -> Refused:
    return Refused(401)


def misbehaving() -> BaseChatModel:
    return answering("x" * 21)


@pytest.mark.parametrize(
    ("primary", "fallback", "expected", "wait"),
    [
        (limited("600"), limited("60"), QuotaUsedUpError, 60),
        (limited("60"), limited("600"), QuotaUsedUpError, 60),
        (limited(), limited("600"), QuotaUsedUpError, 600),
        (limited("600"), limited(), QuotaUsedUpError, 600),
        (limited(), limited(), QuotaUsedUpError, None),
        (limited("600"), wrong_key(), QuotaUsedUpError, 600),
        (limited("600"), no_credit(), QuotaUsedUpError, 600),
        (limited("600"), None, QuotaUsedUpError, 600),
        (wrong_key(), limited("600"), QuotaUsedUpError, 600),
        (no_credit(), limited("600"), QuotaUsedUpError, 600),
        (no_credit(), wrong_key(), AccountLimitError, None),
        (wrong_key(), no_credit(), ModelProviderError, None),
        (wrong_key(), None, InvalidModelAnswerError, None),
        (no_credit(), None, InvalidModelAnswerError, None),
    ],
)
async def test_two_failures_are_reported_as_the_one_that_waiting_would_help(
    primary: Refused,
    fallback: Refused | None,
    expected: type[Exception],
    wait: float | None,
) -> None:
    second = misbehaving() if fallback is None else failing(fallback)

    with pytest.raises((ModelProviderError, InvalidModelAnswerError)) as raised:
        await chain(failing(primary), second).ainvoke(PROMPT)

    error = raised.value
    assert type(error) is expected
    if isinstance(error, QuotaUsedUpError):
        assert error.wait_seconds == wait
    if expected is ModelProviderError:
        assert isinstance(error, ModelProviderError)
        assert error.status_code == 401
    assert THEIR_WORDS not in everything_an_error_carries(error)


async def test_the_fallback_is_asked_at_once_when_the_wait_is_long() -> None:
    primary = failing(limited("600"), limited("600"))
    fallback = answering("Cook")

    assert await chain(primary, fallback, retries=2).ainvoke(PROMPT) == Job(title="Cook")
    assert (primary.calls, fallback.calls) == (1, 1)


async def test_a_quota_is_not_carried_over_to_the_next_call() -> None:
    model = chain(failing(limited("600"), wrong_key()))

    with pytest.raises(QuotaUsedUpError):
        await model.ainvoke(PROMPT)
    with pytest.raises(ModelProviderError) as raised:
        await model.ainvoke(PROMPT)

    assert type(raised.value) is ModelProviderError
