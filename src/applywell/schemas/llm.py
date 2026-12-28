from enum import StrEnum
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr

StructuredOutputMethod = Literal["function_calling", "json_mode", "json_schema"]
ReasoningEffort = Literal["low", "medium", "high"]


class Provider(StrEnum):
    GROQ = "groq"
    GOOGLE_GENAI = "google_genai"
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    OPENROUTER = "openrouter"
    OLLAMA = "ollama"


SUPPORTED_PROVIDERS = ", ".join(Provider)
PROVIDERS_WITHOUT_JSON_MODE = frozenset({Provider.ANTHROPIC, Provider.OPENROUTER})
PROVIDER_NAMES = {
    Provider.GROQ: "Groq",
    Provider.GOOGLE_GENAI: "Google",
    Provider.OPENAI: "OpenAI",
    Provider.ANTHROPIC: "Anthropic",
    Provider.OPENROUTER: "OpenRouter",
    Provider.OLLAMA: "Ollama",
}
PATHS_ADDED_BY_THE_CLIENT = {
    Provider.GROQ: "/openai/v1",
    Provider.GOOGLE_GENAI: "/v1beta",
    Provider.ANTHROPIC: "/v1",
    Provider.OLLAMA: "/v1",
}


class SumAnswer(BaseModel):
    """The answer to a small sum."""

    total: int = Field(description="The two numbers added together", ge=0, le=1000)


class ModelChoice(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: Provider
    name: str
    api_key: SecretStr | None
    base_url: str | None

    @property
    def recipient(self) -> str:
        """Who receives what the model is sent, in words for the person it is about."""
        host = urlsplit(self.base_url).hostname if self.base_url else None
        return host or PROVIDER_NAMES[self.provider]

    @classmethod
    def from_variables(
        cls, prefix: str, model: str, api_key: SecretStr | None, base_url: str | None
    ) -> Self:
        provider_name, _, name = model.partition(":")
        if provider_name not in Provider or not name:
            raise ValueError(
                f"{prefix}_MODEL must be provider:model, with one of these providers: "
                f"{SUPPORTED_PROVIDERS}"
            )
        provider = Provider(provider_name)
        if provider is Provider.OLLAMA and api_key:
            raise ValueError(f"{prefix}_API_KEY must be empty, because ollama takes no key")
        is_compatible_server = provider is Provider.OPENAI and base_url is not None
        if not api_key and provider is not Provider.OLLAMA and not is_compatible_server:
            raise ValueError(f"{prefix}_API_KEY is required for {provider}")
        address = None if base_url is None else _server_address(prefix, provider, base_url)
        return cls(provider=provider, name=name, api_key=api_key, base_url=address)


def _server_address(prefix: str, provider: Provider, base_url: str) -> str:
    refusal = (
        f"{prefix}_BASE_URL must be an http or https address "
        "without a user name, password, query or fragment"
    )
    try:
        parts = urlsplit(base_url)
        _ = parts.port
    except ValueError:
        raise ValueError(refusal) from None
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError(refusal)
    if "@" in parts.netloc or parts.query or parts.fragment:
        raise ValueError(refusal)
    address = base_url.rstrip("/")
    return address.removesuffix(PATHS_ADDED_BY_THE_CLIENT.get(provider, ""))
