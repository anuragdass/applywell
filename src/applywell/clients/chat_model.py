import asyncio
import json
import logging
import math
import traceback
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from functools import partial
from typing import assert_never

import httpx
import httpx2
from langchain.chat_models import init_chat_model
from langchain_core.exceptions import ModelError, OutputParserException
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, convert_to_messages
from langchain_core.prompt_values import PromptValue
from langchain_core.runnables import Runnable, RunnableConfig, RunnableLambda
from langchain_core.runnables.retry import ExponentialJitterParams
from langchain_core.utils.json import parse_json_markdown
from pydantic import BaseModel, ValidationError

from applywell.clients.provider_limits import provider_limit, refuses_the_key
from applywell.config import Settings
from applywell.schemas.llm import (
    ModelChoice,
    Provider,
    ReasoningEffort,
    StructuredOutputMethod,
)

LOGGERS_THAT_RECORD_PROMPTS = (
    "anthropic",
    "google_genai",
    "groq",
    "httpcore",
    "openai",
    "openrouter",
)
KEY_FOR_SERVERS_WITHOUT_ONE = "no-key-needed"
NORMAL_FINISHES = {
    Provider.GROQ: ("finish_reason", frozenset({"stop", "tool_calls"})),
    Provider.GOOGLE_GENAI: ("finish_reason", frozenset({"STOP"})),
    Provider.OPENAI: ("finish_reason", frozenset({"stop", "tool_calls", "completed"})),
    Provider.ANTHROPIC: ("stop_reason", frozenset({"end_turn", "tool_use", "stop_sequence"})),
    Provider.OPENROUTER: ("finish_reason", frozenset({"stop", "tool_calls"})),
    Provider.OLLAMA: ("done_reason", frozenset({"stop"})),
}
CUT_OFF_FINISHES = {
    Provider.GROQ: ("finish_reason", "length"),
    Provider.GOOGLE_GENAI: ("finish_reason", "MAX_TOKENS"),
    # Set for both of its APIs, which word their own reasons differently.
    Provider.OPENAI: ("normalized_finish_reason", "length"),
    Provider.ANTHROPIC: ("stop_reason", "max_tokens"),
    Provider.OPENROUTER: ("finish_reason", "length"),
    Provider.OLLAMA: ("done_reason", "length"),
}
CUT_OFF_ERROR_NAME = "LengthFinishReasonError"
# Groq and OpenAI can refuse a cut answer with HTTP 400, and only these words say why.
GROQ_CUT_OFF_SENTENCE = "max completion tokens reached before generating a valid document"
CUT_OFF_MESSAGES = (GROQ_CUT_OFF_SENTENCE, "max_tokens or model output limit was reached")
UNFINISHED_ANSWER_ERROR_NAMES = frozenset({"ContentFilterFinishReasonError"})
TIMEOUT_ERRORS = (TimeoutError, httpx.TimeoutException, httpx2.TimeoutException)
NETWORK_ERRORS = (ConnectionError, TimeoutError, httpx.TransportError, httpx2.TransportError)
# Models that can be asked to hold to a schema. The answer can still be refused as malformed.
STRICT_SCHEMA_MODELS = {
    Provider.GROQ: frozenset({"openai/gpt-oss-20b", "openai/gpt-oss-120b"}),
}
# Others have models that refuse the parameter, so they get one only from LLM_TEMPERATURE.
PROVIDERS_THAT_TAKE_A_TEMPERATURE = frozenset({Provider.GROQ, Provider.OLLAMA})
# Groq allows 1,024 tokens unless asked for more; the others allow as much as their model can give.
PROVIDERS_WITH_LITTLE_ROOM_BY_DEFAULT = frozenset({Provider.GROQ})
# LangChain's model profiles name no reasoning effort levels for Groq; its API reference does.
GROQ_MODELS_THAT_TAKE_A_REASONING_EFFORT = frozenset(
    {"openai/gpt-oss-20b", "openai/gpt-oss-120b", "qwen/qwen3.8-27b"}
)
RETRY_WAIT = ExponentialJitterParams(initial=1, exp_base=2, jitter=1)
# The provider or a setting causes these, whatever was sent, and so every server error.
STATUSES_OF_THE_PROVIDER_OR_A_SETTING = frozenset(
    {
        httpx.codes.UNAUTHORIZED,
        httpx.codes.FORBIDDEN,
        httpx.codes.NOT_FOUND,
        httpx.codes.REQUEST_TIMEOUT,
    }
)


class AiNotConfiguredError(Exception):
    """No AI model is set: LLM_MODEL is empty."""


class ModelInputError(Exception):
    """The prompt cannot be turned into messages. Its content is left out."""


class InvalidModelAnswerError(Exception):
    """The model did not give a complete answer in the requested schema. It is not kept."""


class CutOffAnswerError(InvalidModelAnswerError):
    """The answer needed more room than it had: LLM_MAX_OUTPUT_TOKENS gives it more."""


class EmptyAnswerError(InvalidModelAnswerError):
    """The provider refused an answer with nothing in it, as when reasoning used all the room."""


class UnreportedFinishError(InvalidModelAnswerError):
    """The answer was refused because the server did not say why the model stopped."""


class NetworkFailure(StrEnum):
    TIMED_OUT = "timed_out"
    UNREACHABLE = "unreachable"


class ModelProviderError(Exception):
    """The provider call failed. Its own message is dropped: it can quote the prompt."""

    refuses_the_account = False
    raised_at: str | None = None

    def __init__(
        self,
        provider: Provider,
        error_name: str,
        status_code: int | None,
        network_failure: NetworkFailure | None,
    ) -> None:
        status = "" if status_code is None else f", HTTP {status_code}"
        super().__init__(f"The {provider} model call failed ({error_name}{status})")
        self.provider = provider
        self.error_name = error_name
        self.status_code = status_code
        self.network_failure = network_failure

    @property
    def blames_the_call(self) -> bool:
        """Whether what was sent may be the cause: all that is not the provider or a setting."""
        if self.refuses_the_account or self.network_failure:
            return False
        status = self.status_code
        if status is None:
            return True
        server_error = status >= httpx.codes.INTERNAL_SERVER_ERROR
        return not server_error and status not in STATUSES_OF_THE_PROVIDER_OR_A_SETTING

    @property
    def cause(self) -> str:
        if self.network_failure:
            return self.network_failure.value
        return self.error_name if self.status_code is None else f"HTTP {self.status_code}"


class QuotaUsedUpError(ModelProviderError):
    """A limit that refills is used up: the same call can work after a wait."""

    refuses_the_account = True

    def __init__(
        self,
        provider: Provider,
        error_name: str,
        status_code: int,
        wait_seconds: float | None,
    ) -> None:
        super().__init__(provider, error_name, status_code, None)
        self.wait_seconds = wait_seconds


class AccountLimitError(ModelProviderError):
    """No credit left, or a spending limit reached: waiting does not help."""

    refuses_the_account = True

    def __init__(self, provider: Provider, error_name: str, status_code: int) -> None:
        super().__init__(provider, error_name, status_code, None)


class RefusedKeyError(ModelProviderError):
    """The provider does not accept the key, and said so with the status of a bad request."""

    refuses_the_account = True


class ErrorDetail(BaseModel):
    message: object = None
    failed_generation: object = None


class ProviderErrorBody(ErrorDetail):
    error: ErrorDetail | None = None


@dataclass(frozen=True)
class CandidateModel:
    model: BaseChatModel
    provider: Provider
    strict_schema: bool = False


@dataclass
class Exchange:
    """One call's messages, and the used-up quotas met on the way to its answer."""

    messages: list[BaseMessage]
    used_up: list[QuotaUsedUpError] = field(default_factory=list)


@dataclass(frozen=True)
class AnswerDefaults:
    """What one chain asks of a model when the settings do not say."""

    temperature: float | None = None
    max_output_tokens: int | None = None
    reasoning_effort: ReasoningEffort | None = None


NO_DEFAULTS = AnswerDefaults()


def structured_model[AnswerT: BaseModel](
    settings: Settings, schema: type[AnswerT], *, defaults: AnswerDefaults = NO_DEFAULTS
) -> Runnable[LanguageModelInput, AnswerT]:
    """Build the configured model for one schema. The runnable is asynchronous only."""
    choices = settings.chat_models()
    if not choices:
        raise AiNotConfiguredError("Set LLM_MODEL to use the AI features")
    return structured_chain(
        [build_chat_model(settings, choice, defaults) for choice in choices],
        schema,
        method=settings.llm_structured_output_method,
        max_retries=settings.llm_max_retries,
        timeout_seconds=settings.llm_timeout_seconds,
    )


def structured_chain[AnswerT: BaseModel](
    candidates: Sequence[CandidateModel],
    schema: type[AnswerT],
    *,
    method: StructuredOutputMethod | None,
    max_retries: int,
    timeout_seconds: float,
) -> Runnable[LanguageModelInput, AnswerT]:
    primary, *fallbacks = [
        _answering_step(candidate, schema, method, max_retries, timeout_seconds)
        for candidate in candidates
    ]
    chain = (
        primary.with_fallbacks(fallbacks, exceptions_to_handle=(ModelProviderError,))
        if fallbacks
        else primary
    )

    async def answer(exchange: Exchange, config: RunnableConfig) -> AnswerT:
        try:
            return await chain.ainvoke(exchange, config)
        except (InvalidModelAnswerError, ModelProviderError) as error:
            # A quota that refills is reported before any other failure: waiting then helps.
            failure = min(exchange.used_up, key=_stated_wait_order, default=error)
        raise failure

    return RunnableLambda(_as_exchange) | RunnableLambda(answer)


def longest_wait_seconds(max_retries: int, timeout_seconds: float) -> int:
    """How long one model can take in all: every attempt timing out, and the waits between."""
    waits = _shortest_pauses(max_retries) + max_retries * RETRY_WAIT["jitter"]
    return math.ceil((max_retries + 1) * timeout_seconds + waits)


def _shortest_pauses(max_retries: int) -> float:
    return sum(
        RETRY_WAIT["initial"] * RETRY_WAIT["exp_base"] ** retry for retry in range(max_retries)
    )


def _stated_wait_order(error: QuotaUsedUpError) -> tuple[bool, float]:
    return error.wait_seconds is None, error.wait_seconds or 0


def build_chat_model(
    settings: Settings, choice: ModelChoice, defaults: AnswerDefaults = NO_DEFAULTS
) -> CandidateModel:
    _keep_prompts_out_of_the_logs()
    key = choice.api_key.get_secret_value() if choice.api_key else None
    options: dict[str, object] = {}
    if choice.base_url:
        options["base_url"] = choice.base_url
    temperature = settings.llm_temperature
    if temperature is None and choice.provider in PROVIDERS_THAT_TAKE_A_TEMPERATURE:
        temperature = defaults.temperature
    if temperature is not None:
        options["temperature"] = temperature
    room, effort = settings.llm_max_output_tokens, settings.llm_reasoning_effort
    # A chain asks for a low effort only where the room is small enough for it to matter.
    if choice.provider in PROVIDERS_WITH_LITTLE_ROOM_BY_DEFAULT:
        room = room or defaults.max_output_tokens
        effort = effort or defaults.reasoning_effort
    if room is not None:
        options |= _room_option(choice.provider, room)
    timeout = settings.llm_timeout_seconds
    match choice.provider:
        case Provider.GROQ | Provider.ANTHROPIC:
            options.update(api_key=key, timeout=timeout, max_retries=0)
        case Provider.OPENAI:
            options.update(api_key=key or KEY_FOR_SERVERS_WITHOUT_ONE, timeout=timeout)
            options.update(max_retries=0)
        case Provider.GOOGLE_GENAI:
            # This client counts attempts, not retries.
            options.update(api_key=key, timeout=timeout, max_retries=1, vertexai=False)
        case Provider.OPENROUTER:
            # Its client retries for up to an hour unless told not to; it takes milliseconds.
            options.update(
                api_key=key,
                timeout=int(timeout * 1000),
                max_retries=0,
                model_kwargs={"retries": None},
            )
        case Provider.OLLAMA:
            options.update(client_kwargs={"timeout": timeout})
        case _:
            assert_never(choice.provider)
    model = _chat_model(choice, options)
    # Only the built model has the profile that says which efforts it takes.
    if effort and _takes_effort(choice, model, effort):
        model = _chat_model(choice, options | _effort_option(choice.provider, effort))
    strict_schema = choice.name in STRICT_SCHEMA_MODELS.get(choice.provider, frozenset())
    return CandidateModel(model, choice.provider, strict_schema)


def _chat_model(choice: ModelChoice, options: dict[str, object]) -> BaseChatModel:
    return init_chat_model(
        choice.name,
        model_provider=choice.provider.value,
        configurable_fields=None,
        config_prefix=None,
        **options,
    )


def _takes_effort(choice: ModelChoice, model: BaseChatModel, effort: ReasoningEffort) -> bool:
    if choice.provider is Provider.GROQ:
        return choice.name in GROQ_MODELS_THAT_TAKE_A_REASONING_EFFORT
    return effort in (model.profile or {}).get("reasoning_effort_levels", ())


def _effort_option(provider: Provider, effort: ReasoningEffort) -> dict[str, object]:
    if provider is Provider.OPENROUTER:
        return {"reasoning": {"effort": effort}}
    return {"reasoning_effort": effort}


def _room_option(provider: Provider, tokens: int) -> dict[str, object]:
    match provider:
        case Provider.GROQ:
            # Its `max_tokens` field sends the parameter that Groq has deprecated.
            return {"model_kwargs": {"max_completion_tokens": tokens}}
        case Provider.OLLAMA:
            return {"num_predict": tokens}
        case _:
            return {"max_tokens": tokens}


def _as_exchange(prompt: LanguageModelInput) -> Exchange:
    return Exchange(_as_messages(prompt))


def _as_messages(prompt: LanguageModelInput) -> list[BaseMessage]:
    try:
        match prompt:
            case PromptValue():
                return prompt.to_messages()
            case str():
                return [HumanMessage(content=prompt)]
            case _:
                return convert_to_messages(prompt)
    except ValidationError as error:
        problem = "; ".join(
            f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
            for item in error.errors(include_url=False, include_input=False, include_context=False)
        )
    except (KeyError, NotImplementedError, TypeError, ValueError) as error:
        problem = type(error).__name__
    raise ModelInputError(f"The prompt is not valid: {problem}")


def _answering_step[AnswerT: BaseModel](
    candidate: CandidateModel,
    schema: type[AnswerT],
    method: StructuredOutputMethod | None,
    max_retries: int,
    timeout_seconds: float,
) -> Runnable[Exchange, AnswerT]:
    arguments: dict[str, object] = {} if method is None else {"method": method}
    if candidate.strict_schema and method in (None, "json_schema"):
        arguments = {"method": "json_schema", "strict": True}
    structured: Runnable[LanguageModelInput, object] = candidate.model.with_structured_output(
        schema, include_raw=True, **arguments
    )

    async def attempt(messages: list[BaseMessage], config: RunnableConfig) -> object:
        # The clients' own timeouts restart with every byte; this one limits the whole attempt.
        async with asyncio.timeout(timeout_seconds):
            return await structured.ainvoke(messages, config)

    attempts = RunnableLambda(attempt).with_retry(
        retry_if_exception_type=partial(
            _is_transient, candidate.provider, _shortest_pauses(max_retries)
        ),
        stop_after_attempt=max_retries + 1,
        exponential_jitter_params=RETRY_WAIT,
    )

    async def answer(exchange: Exchange, config: RunnableConfig) -> AnswerT:
        try:
            result = await attempts.ainvoke(exchange.messages, config)
        except Exception as error:
            failure = _safe_failure(candidate.provider, schema, error)
        else:
            return _complete_answer(candidate.provider, schema, result)
        if isinstance(failure, QuotaUsedUpError):
            exchange.used_up.append(failure)
        # Raised outside the handler, so the provider's error is not attached as context.
        raise failure

    return RunnableLambda(answer)


def _complete_answer[AnswerT: BaseModel](
    provider: Provider, schema: type[AnswerT], result: object
) -> AnswerT:
    match result:
        case {"raw": AIMessage() as raw, "parsed": parsed} if isinstance(parsed, schema):
            if _finished_normally(provider, raw):
                return parsed
    match result:
        case {"raw": AIMessage() as raw} if _ran_out_of_room(provider, raw):
            raise _invalid_answer(schema, CutOffAnswerError)
        case {"raw": AIMessage() as raw} if _finish_reason(provider, raw) is None:
            raise _invalid_answer(schema, UnreportedFinishError)
    raise _invalid_answer(schema)


def _finish_reason(provider: Provider, raw: AIMessage) -> object:
    key, _ = NORMAL_FINISHES[provider]
    return raw.response_metadata.get(key)


def _ran_out_of_room(provider: Provider, raw: AIMessage) -> bool:
    key, cut_off_reason = CUT_OFF_FINISHES[provider]
    return raw.response_metadata.get(key) == cut_off_reason


def _finished_normally(provider: Provider, raw: AIMessage) -> bool:
    _, normal_reasons = NORMAL_FINISHES[provider]
    if _finish_reason(provider, raw) not in normal_reasons:
        return False
    if raw.tool_calls:
        return True
    # The schema parser repairs cut-off JSON, so the text must also be complete on its own.
    try:
        parse_json_markdown(raw.text, parser=partial(json.loads, strict=False))
    except json.JSONDecodeError:
        return False
    return True


def _invalid_answer(
    schema: type[BaseModel], kind: type[InvalidModelAnswerError] = InvalidModelAnswerError
) -> InvalidModelAnswerError:
    return kind(f"The AI model gave no complete answer that fits {schema.__name__}")


def _safe_failure(
    provider: Provider, schema: type[BaseModel], error: Exception
) -> InvalidModelAnswerError | ModelProviderError:
    if kind := _kind_of_bad_answer(schema, error):
        return _invalid_answer(schema, kind)
    status = _status_code(error)
    if status is not None and (limit := provider_limit(provider, status, error)):
        if limit.refills:
            return QuotaUsedUpError(provider, type(error).__name__, status, limit.wait_seconds)
        return AccountLimitError(provider, type(error).__name__, status)
    if status == httpx.codes.BAD_REQUEST and refuses_the_key(error):
        return RefusedKeyError(provider, type(error).__name__, status, None)
    network_failure = _network_failure(error) if status is None else None
    failure = ModelProviderError(provider, type(error).__name__, status, network_failure)
    # No refusal and no lost connection: something unforeseen, to be found in the log.
    if not network_failure and (status is None or status < httpx.codes.BAD_REQUEST):
        failure.raised_at = _place_of(error)
    return failure


def _kind_of_bad_answer(
    schema: type[BaseModel], error: Exception
) -> type[InvalidModelAnswerError] | None:
    if type(error).__name__ == CUT_OFF_ERROR_NAME or _refuses_a_cut_off_answer(error):
        return CutOffAnswerError
    if _refuses_an_empty_answer(error):
        return EmptyAnswerError
    if (
        isinstance(error, OutputParserException)
        or _rejects_the_schema(schema, error)
        or type(error).__name__ in UNFINISHED_ANSWER_ERROR_NAMES
        or _quotes_a_rejected_generation(error)
    ):
        return InvalidModelAnswerError
    return None


def _place_of(error: BaseException) -> str:
    """Where it was raised, without its text, which can quote the prompt."""
    *_, (frame, line) = traceback.walk_tb(error.__traceback__)
    return f"{frame.f_code.co_filename}:{line} in {frame.f_code.co_name}"


def _network_failure(error: BaseException) -> NetworkFailure | None:
    # The clients wrap the transport's error once or twice.
    causes = tuple(_causes(error))
    if any(isinstance(cause, TIMEOUT_ERRORS) for cause in causes):
        return NetworkFailure.TIMED_OUT
    if any(isinstance(cause, NETWORK_ERRORS) for cause in causes):
        return NetworkFailure.UNREACHABLE
    return None


def _causes(error: BaseException | None) -> Iterator[BaseException]:
    while error is not None:
        yield error
        error = error.__cause__


def _rejects_the_schema(schema: type[BaseModel], error: Exception) -> bool:
    title = schema.model_config.get("title") or schema.__name__
    return isinstance(error, ValidationError) and error.title == title


def _error_detail(error: Exception) -> ErrorDetail | None:
    try:
        body = ProviderErrorBody.model_validate(getattr(error, "body", None))
    except ValidationError:
        return None
    return body.error or body


def _refuses_a_cut_off_answer(error: Exception) -> bool:
    detail = _error_detail(error)
    if detail is None or _status_code(error) != httpx.codes.BAD_REQUEST:
        return False
    # Text the model wrote is never searched, so only the whole sentence counts there.
    if detail.failed_generation == GROQ_CUT_OFF_SENTENCE:
        return True
    message = detail.message
    return isinstance(message, str) and any(words in message for words in CUT_OFF_MESSAGES)


def _refuses_an_empty_answer(error: Exception) -> bool:
    detail = _error_detail(error)
    return (
        _status_code(error) == httpx.codes.BAD_REQUEST
        and detail is not None
        and detail.failed_generation == ""
    )


def _quotes_a_rejected_generation(error: Exception) -> bool:
    # Groq answers HTTP 400 with the model's own text when the model writes a bad answer.
    detail = _error_detail(error)
    return detail is not None and detail.failed_generation is not None


def _status_code(error: BaseException) -> int | None:
    # Gemini's errors keep the status on the SDK error they were raised from.
    for source in (error, error.__cause__):
        for attribute in ("status_code", "code"):
            if isinstance(status := getattr(source, attribute, None), int):
                return status
    return None


def _is_transient(provider: Provider, pauses_seconds: float, error: BaseException) -> bool:
    status = _status_code(error)
    if limit := provider_limit(provider, status, error):
        # A wait the retries would not reach is left to the fallback model or the caller.
        return limit.refills and (limit.wait_seconds or 0) <= pauses_seconds
    if isinstance(error, NETWORK_ERRORS):
        return True
    if isinstance(error, ModelError) and error.is_retryable:
        return True
    if isinstance(error.__cause__, NETWORK_ERRORS):
        return True
    return status is not None and (
        status == httpx.codes.REQUEST_TIMEOUT or status >= httpx.codes.INTERNAL_SERVER_ERROR
    )


def _keep_prompts_out_of_the_logs() -> None:
    for name in LOGGERS_THAT_RECORD_PROMPTS:
        logger = logging.getLogger(name)
        if logger.getEffectiveLevel() < logging.INFO:
            logger.setLevel(logging.INFO)
