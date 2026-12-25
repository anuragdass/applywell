from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import httpx2
import pytest

from applywell.clients.provider_limits import LONGEST_WAIT_SECONDS, ProviderLimit, provider_limit
from applywell.schemas.llm import Provider

THEIR_WORDS = "org_01hsecret has used 6000 of 6000 tokens"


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
