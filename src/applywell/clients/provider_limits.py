"""What a provider's error says about the account: its limits, and whether its key is known."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Annotated

import httpx
import httpx2
from pydantic import BaseModel, Field, Json, TypeAdapter, ValidationError

from applywell.schemas.llm import Provider

LONGEST_WAIT_SECONDS = 24 * 60 * 60
LONGEST_BELIEVABLE_WAIT_SECONDS = 31 * LONGEST_WAIT_SECONDS
# Credit and spending limits: they last until the owner of the account does something.
ACCOUNT_LIMIT_CODES = frozenset(
    {
        "insufficient_quota",
        "billing_not_active",
        "credit_balance_exhausted",
        "api_key_spend_limit_exceeded",
        "project_spend_limit_exceeded",
        "organization_spend_limit_exceeded",
        "organization_usage_limit_exceeded",
        "enforced_spend_limit_reached",
    }
)
OPENROUTER_REFILLING_BUDGET = "openrouter_in_flight_budget"
# The two below come with other statuses than a limit usually does: Groq's 400, OpenRouter's 403.
BLOCKED_FOR_SPENDING_CODE = "blocked_api_access"
OPENROUTER_SPENT_BUDGETS = (
    "openrouter_key_limit",
    "openrouter_workspace_budget",
    "openrouter_guardrail_budget",
)
# Google answers 400, not 401, to a key that it does not know.
UNKNOWN_KEY_REASON = "API_KEY_INVALID"
LIMIT_STATUSES = (
    httpx.codes.BAD_REQUEST,
    httpx.codes.PAYMENT_REQUIRED,
    httpx.codes.FORBIDDEN,
    httpx.codes.TOO_MANY_REQUESTS,
)

NUMBER: TypeAdapter[float] = TypeAdapter(Annotated[float, Field(allow_inf_nan=False)])
JSON_OBJECT: TypeAdapter[dict[str, object]] = TypeAdapter(Json[dict[str, object]])


class ErrorFields(BaseModel):
    code: object = None
    type: object = None
    details: object = None
    metadata: object = None


class ErrorEnvelope(BaseModel):
    error: object = None


class SpendDetail(BaseModel):
    error_code: str


class ReasonDetail(BaseModel):
    reason: str


class RetryDetail(BaseModel):
    retry_delay: str = Field(alias="retryDelay")


class RouterMetadata(BaseModel):
    limit_source: object = None
    headers: object = None


ROUTER_HEADERS: TypeAdapter[dict[str, str]] = TypeAdapter(dict[str, str])


@dataclass(frozen=True)
class ProviderLimit:
    refills: bool
    wait_seconds: float | None = None


def provider_limit(
    provider: Provider, status: int | None, error: BaseException
) -> ProviderLimit | None:
    """Say which limit the error reports, if it reports one."""
    if status not in LIMIT_STATUSES:
        return None
    chain = tuple(_chain(error))
    fields = tuple(found for link in chain if (found := _error_fields(link)) is not None)
    wait = max(_stated_waits(chain, fields), default=None)
    match status:
        case httpx.codes.BAD_REQUEST:
            blocked = BLOCKED_FOR_SPENDING_CODE in _codes(fields)
            return ProviderLimit(refills=False) if blocked else None
        case httpx.codes.FORBIDDEN:
            spent = any(
                metadata.limit_source in OPENROUTER_SPENT_BUDGETS
                for metadata in _router_metadata(fields)
            )
            return ProviderLimit(refills=False) if spent else None
        case httpx.codes.PAYMENT_REQUIRED:
            refills = wait is not None and _is_a_refilling_budget(provider, fields)
        case _:
            if provider is Provider.OPENROUTER and _says_not_to_retry(chain):
                # The request alone is over a capacity limit, so no wait lets it through.
                return None
            refills = not any(code in ACCOUNT_LIMIT_CODES for code in _codes(fields))
    return ProviderLimit(refills, wait if refills else None)


def refuses_the_key(error: BaseException) -> bool:
    return any(
        (detail := _valid(ReasonDetail, item)) is not None and detail.reason == UNKNOWN_KEY_REASON
        for link in _chain(error)
        if (fields := _error_fields(link)) is not None and isinstance(fields.details, list)
        for item in fields.details
    )


def _chain(error: BaseException) -> Iterator[BaseException]:
    link: BaseException | None = error
    while link is not None:
        yield link
        # Ollama's client raises `from None`, which leaves the response only on the context.
        link = link.__cause__ or link.__context__


def _valid[ModelT: BaseModel](model: type[ModelT], data: object) -> ModelT | None:
    try:
        return model.model_validate(data)
    except ValidationError:
        return None


def _error_fields(error: BaseException) -> ErrorFields | None:
    # Gemini keeps the body in `details`; OpenRouter's is still text.
    body: object = getattr(error, "body", None) or getattr(error, "details", None)
    if isinstance(body, str):
        try:
            body = JSON_OBJECT.validate_python(body)
        except ValidationError:
            return None
    envelope = _valid(ErrorEnvelope, body)
    if envelope is None:
        return None
    return _valid(ErrorFields, envelope.error) or _valid(ErrorFields, body)


def _codes(fields: tuple[ErrorFields, ...]) -> Iterator[str]:
    for found in fields:
        spend = _valid(SpendDetail, found.details)
        for code in (found.code, found.type, spend.error_code if spend else None):
            if isinstance(code, str):
                yield code


def _router_metadata(fields: tuple[ErrorFields, ...]) -> Iterator[RouterMetadata]:
    for found in fields:
        if metadata := _valid(RouterMetadata, found.metadata):
            yield metadata


def _is_a_refilling_budget(provider: Provider, fields: tuple[ErrorFields, ...]) -> bool:
    return provider is Provider.OPENROUTER and any(
        metadata.limit_source == OPENROUTER_REFILLING_BUDGET
        for metadata in _router_metadata(fields)
    )


def _says_not_to_retry(chain: tuple[BaseException, ...]) -> bool:
    return any(
        headers.get("x-should-retry") == "false"
        for link in chain
        for headers in _response_headers(link)
    )


def _stated_waits(
    chain: tuple[BaseException, ...], fields: tuple[ErrorFields, ...]
) -> Iterator[float]:
    for link in chain:
        for headers in _response_headers(link):
            yield from _header_waits(headers)
    for headers in _reported_headers(fields):
        yield from _header_waits(headers)
    yield from _retry_delays(fields)


def _response_headers(error: BaseException) -> Iterator[httpx.Headers | httpx2.Headers]:
    for attribute in ("response", "raw_response"):
        response: object = getattr(error, attribute, None)
        if isinstance(response, httpx.Response | httpx2.Response):
            yield response.headers


def _reported_headers(fields: tuple[ErrorFields, ...]) -> Iterator[httpx.Headers]:
    for metadata in _router_metadata(fields):
        try:
            yield httpx.Headers(ROUTER_HEADERS.validate_python(metadata.headers))
        except ValidationError, UnicodeEncodeError:
            continue


def _header_waits(headers: httpx.Headers | httpx2.Headers) -> Iterator[float]:
    for value in headers.get_list("retry-after-ms"):
        yield from _believable(_number(value), scale=0.001)
    for value in headers.get_list("retry-after"):
        if (until := _seconds_until_date(value)) is not None:
            yield from _believable(until)
        else:
            for part in value.split(","):
                yield from _believable(_number(part))
    # OpenRouter's time the limit starts again, in milliseconds since 1970.
    for value in headers.get_list("x-ratelimit-reset"):
        if (reset := _number(value)) is not None:
            yield from _believable(reset / 1000 - datetime.now(UTC).timestamp())


def _retry_delays(fields: tuple[ErrorFields, ...]) -> Iterator[float]:
    for found in fields:
        if not isinstance(found.details, list):
            continue
        for item in found.details:
            detail = _valid(RetryDetail, item)
            if detail and detail.retry_delay.endswith("s"):
                yield from _believable(_number(detail.retry_delay.removesuffix("s")))


def _number(text: str) -> float | None:
    try:
        return NUMBER.validate_python(text)
    except ValidationError:
        return None


def _seconds_until_date(text: str) -> float | None:
    try:
        date = parsedate_to_datetime(text)
    except OverflowError, TypeError, ValueError:
        return None
    if date.tzinfo is None:
        date = date.replace(tzinfo=UTC)
    return (date - datetime.now(UTC)).total_seconds()


def _believable(seconds: float | None, *, scale: float = 1) -> Iterator[float]:
    if seconds is not None and 0 <= seconds * scale <= LONGEST_BELIEVABLE_WAIT_SECONDS:
        yield min(seconds * scale, LONGEST_WAIT_SECONDS)
