import math
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import get_args

import httpx

from applywell.chains.model_check import answers_correctly
from applywell.clients.chat_model import (
    AccountLimitError,
    InvalidModelAnswerError,
    ModelProviderError,
    NetworkFailure,
    QuotaUsedUpError,
    UnreportedFinishError,
    longest_wait_seconds,
)
from applywell.config import Settings
from applywell.schemas.llm import (
    PROVIDERS_WITHOUT_JSON_MODE,
    ModelChoice,
    Provider,
    StructuredOutputMethod,
)

NO_MODEL = (
    "No AI model is set up. Set LLM_MODEL to provider:model, for example "
    "groq:openai/gpt-oss-120b, and LLM_API_KEY to your key, then run this again."
)
WAITS_TOLD_IN_HOURS_FROM_MINUTES = 120
SEE_README = 'see the Ollama note under "AI model" in README.md'


@dataclass(frozen=True)
class CheckedModel:
    label: str
    variables: str
    choice: ModelChoice
    # What it is asked with: the vision model has a method of its own.
    settings: Settings

    @property
    def method_setting(self) -> str:
        prefix = "LLM_VISION" if self.variables == "LLM_VISION" else "LLM"
        return f"{prefix}_STRUCTURED_OUTPUT_METHOD"

    @property
    def runs_on_a_named_server(self) -> bool:
        return self.choice.provider is Provider.OLLAMA or self.choice.base_url is not None

    @property
    def settings_to_check(self) -> tuple[str, ...]:
        names = ["MODEL"]
        if self.choice.provider is not Provider.OLLAMA:
            names.append("API_KEY")
        if self.runs_on_a_named_server:
            names.append("BASE_URL")
        return tuple(f"{self.variables}_{name}" for name in names)


async def check(settings: Settings) -> int:
    choices = settings.chat_models()
    if not choices:
        sys.stderr.write(f"{NO_MODEL}\n")
        return 1
    labels = (("main model", "LLM"), ("fallback model", "LLM_FALLBACK"))
    models = [
        CheckedModel(label, variables, choice, settings)
        for (label, variables), choice in zip(labels, choices, strict=False)
    ]
    if vision := settings.vision_model():
        models.append(CheckedModel("vision model", "LLM_VISION", vision, settings.for_pictures()))
    status = 0
    for model in models:
        label, choice = model.label, model.choice
        problem = await _problem_with(model)
        if problem is None:
            _say(f"The {label} works: {choice.provider}:{choice.name} answered correctly.")
        else:
            sys.stderr.write(f"The {label} does not work. {problem}\n")
            status = 1
    return status


def _say(sentence: str) -> None:
    sys.stdout.write(f"{sentence}\n")
    sys.stdout.flush()


async def _problem_with(model: CheckedModel) -> str | None:
    settings = model.settings
    wait = longest_wait_seconds(settings.llm_max_retries, settings.llm_timeout_seconds)
    _say(
        f"Asking the {model.label} ({model.variables}_MODEL="
        f"{model.choice.provider}:{model.choice.name}) one small question. "
        f"Please wait; this takes about {wait} seconds at most."
    )
    try:
        correct = await answers_correctly(settings, model.choice)
    except UnreportedFinishError:
        server = (
            f"another server in {model.variables}_BASE_URL or " if model.choice.base_url else ""
        )
        return (
            "Its server does not say whether an answer is complete, so Applywell refuses every "
            f"answer from it. Use {server}another model in {model.variables}_MODEL."
        )
    except InvalidModelAnswerError:
        return (
            "It answered, but not completely in the form Applywell needs. Set "
            f"{model.method_setting} to {_other_methods(settings)}, or use another model in "
            f"{model.variables}_MODEL."
        )
    except ModelProviderError as error:
        return _describe_failure(model, error)
    if correct:
        return None
    return f"It answered a simple sum wrongly. Use another model in {model.variables}_MODEL."


def _listed(names: Sequence[str], conjunction: str) -> str:
    *others, last = names
    return f"{', '.join(others)} {conjunction} {last}" if others else last


def _other_methods(settings: Settings) -> str:
    providers = {choice.provider for choice in settings.chat_models()}
    unusable = {settings.llm_structured_output_method}
    if providers & PROVIDERS_WITHOUT_JSON_MODE:
        unusable.add("json_mode")
    return _listed(
        [method for method in get_args(StructuredOutputMethod) if method not in unusable], "or"
    )


def _describe_failure(model: CheckedModel, error: ModelProviderError) -> str:
    if isinstance(error, QuotaUsedUpError | AccountLimitError):
        return _describe_limit(model, error)
    if error.network_failure is NetworkFailure.TIMED_OUT:
        return _describe_timeout(
            model, f"did not answer within {model.settings.llm_timeout_seconds:g} seconds"
        )
    if error.status_code == httpx.codes.REQUEST_TIMEOUT:
        return _describe_timeout(model, "did not answer in time")
    if error.network_failure is NetworkFailure.UNREACHABLE:
        return _describe_unreachable(model)
    if error.status_code is None:
        return (
            f"The call failed ({error.error_name}). "
            f"Check {_listed(model.settings_to_check, 'and')}."
        )
    return _describe_refusal(model, error.status_code)


def _describe_timeout(model: CheckedModel, what_happened: str) -> str:
    server = f" Check {model.variables}_BASE_URL too." if model.runs_on_a_named_server else ""
    return f"Its server {what_happened}. Try again later, or raise LLM_TIMEOUT_SECONDS.{server}"


def _describe_unreachable(model: CheckedModel) -> str:
    if not model.runs_on_a_named_server:
        return (
            "Its provider could not be reached. Check your internet connection and try again, "
            f"or use another provider in {model.variables}_MODEL."
        )
    return (
        f"Its server could not be reached. Check that it is running and that "
        f"{model.variables}_BASE_URL is right. For Ollama on this machine, {SEE_README}."
    )


def _describe_refusal(model: CheckedModel, status: int) -> str:
    variables = model.variables
    match status:
        case _ if status < httpx.codes.BAD_REQUEST:
            return (
                "Its provider did not send a usable answer. Try again later. If it keeps "
                f"happening, check {_listed(model.settings_to_check, 'and')}."
            )
        case httpx.codes.UNAUTHORIZED | httpx.codes.FORBIDDEN:
            return _describe_refused_access(model, status)
        case httpx.codes.NOT_FOUND:
            return _describe_unknown_model(model)
        case _ if status >= httpx.codes.INTERNAL_SERVER_ERROR:
            return (
                f"Its provider has a fault of its own (HTTP {status}). Try again later, or use "
                f"another provider in {variables}_MODEL."
            )
        case _:
            return (
                f"Its provider refused the request (HTTP {status}). Check "
                f"{_listed(model.settings_to_check, 'and')}. If they are right, set "
                f"{model.method_setting} to {_other_methods(model.settings)}, or use another model."
            )


def _describe_limit(model: CheckedModel, error: QuotaUsedUpError | AccountLimitError) -> str:
    variables = _listed(model.settings_to_check, "or")
    if isinstance(error, AccountLimitError):
        return (
            "Its provider says a limit is reached: the account has no credit left or has hit a "
            "spending limit, so waiting will not help. Add credit or raise the limit with the "
            f"provider, or change {variables}."
        )
    return (
        "Its provider says a limit is reached: your plan's requests or tokens are used up for "
        f"now. Try again {_when(error.wait_seconds)}, or change {variables}."
    )


def _when(wait_seconds: float | None) -> str:
    if not wait_seconds:
        return "later"
    minutes = math.ceil(wait_seconds / 60)
    if minutes == 1:
        return "in about a minute"
    if minutes < WAITS_TOLD_IN_HOURS_FROM_MINUTES:
        return f"in about {minutes} minutes"
    return f"in about {round(minutes / 60)} hours"


def _describe_refused_access(model: CheckedModel, status: int) -> str:
    variables = model.variables
    if model.choice.provider is Provider.OLLAMA:
        return f"Its server refused the request (HTTP {status}). Check {variables}_BASE_URL."
    if model.choice.api_key is None:
        return f"Its server needs a key. Set {variables}_API_KEY."
    return (
        f"Its provider refused the key. Check that {variables}_API_KEY is right and may "
        f"use the model in {variables}_MODEL."
    )


def _describe_unknown_model(model: CheckedModel) -> str:
    sentence = (
        "Its server does not know that model. Check the name after the colon in "
        f"{model.variables}_MODEL."
    )
    if model.choice.base_url is not None:
        ending = " (it usually ends in /v1)" if model.choice.provider is Provider.OPENAI else ""
        sentence += f" Also check the address in {model.variables}_BASE_URL{ending}."
    if model.choice.provider is Provider.OLLAMA:
        sentence += f" Ollama must download a model first: ollama pull {model.choice.name}"
    return sentence
