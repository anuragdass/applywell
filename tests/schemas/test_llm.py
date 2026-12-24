import pytest

from applywell.config import ConfigurationError, load_settings

KEY = "sk-very-secret-model-key"

pytestmark = pytest.mark.usefixtures("required_environment")


def test_no_model_is_a_valid_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("LLM_MODEL", "LLM_API_KEY", "LLM_BASE_URL", "LLM_TEMPERATURE"):
        monkeypatch.setenv(name, "")

    settings = load_settings()

    assert settings.chat_models() == ()
    assert settings.llm_temperature is None


def test_the_model_name_keeps_its_colons_and_slashes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_MODEL", "openrouter:meta/llama:free")
    monkeypatch.setenv("LLM_API_KEY", KEY)

    [choice] = load_settings().chat_models()

    assert (choice.provider, choice.name) == ("openrouter", "meta/llama:free")


@pytest.mark.parametrize("model", ["gpt-5", "mistral:large", "groq:", ":name"])
def test_an_unknown_provider_is_refused_with_the_supported_ones(
    monkeypatch: pytest.MonkeyPatch, model: str
) -> None:
    monkeypatch.setenv("LLM_MODEL", model)
    monkeypatch.setenv("LLM_API_KEY", KEY)

    with pytest.raises(
        ConfigurationError,
        match=r"LLM_MODEL .* groq, google_genai, openai, anthropic, openrouter, ollama",
    ):
        load_settings()


@pytest.mark.parametrize(
    ("variables", "problem"),
    [
        ({"LLM_MODEL": "groq:m"}, "LLM_API_KEY is required for groq"),
        ({"LLM_MODEL": "openai:m"}, "LLM_API_KEY is required for openai"),
        ({"LLM_MODEL": "ollama:m", "LLM_API_KEY": KEY}, "LLM_API_KEY must be empty"),
        ({"LLM_API_KEY": KEY}, "LLM_MODEL must be set"),
        ({"LLM_BASE_URL": "http://localhost"}, "LLM_MODEL must be set"),
        ({"LLM_FALLBACK_API_KEY": KEY}, "LLM_FALLBACK_MODEL must be set"),
        ({"LLM_FALLBACK_MODEL": "ollama:m"}, "LLM_MODEL must be set"),
        (
            {"LLM_MODEL": "ollama:m", "LLM_FALLBACK_MODEL": "groq:m"},
            "LLM_FALLBACK_API_KEY is required",
        ),
        ({"LLM_MODEL": "ollama:m", "LLM_BASE_URL": "ftp://host"}, "LLM_BASE_URL must be"),
        ({"LLM_MODEL": "ollama:m", "LLM_BASE_URL": "localhost:11434"}, "LLM_BASE_URL must be"),
        ({"LLM_MODEL": "ollama:m", "LLM_BASE_URL": "http://"}, "LLM_BASE_URL must be"),
        ({"LLM_MODEL": "ollama:m", "LLM_BASE_URL": "http://[::1"}, "LLM_BASE_URL must be"),
        ({"LLM_MODEL": "ollama:m", "LLM_BASE_URL": "http://h:port"}, "LLM_BASE_URL must be"),
        ({"LLM_MODEL": "ollama:m", "LLM_BASE_URL": f"http://u:{KEY}@h"}, "LLM_BASE_URL must be"),
        ({"LLM_MODEL": "ollama:m", "LLM_BASE_URL": f"http://h?key={KEY}"}, "LLM_BASE_URL must"),
        ({"LLM_MODEL": "groq:m", "LLM_API_KEY": "change-me-key"}, "LLM_API_KEY"),
        (
            {
                "LLM_MODEL": "anthropic:m",
                "LLM_API_KEY": KEY,
                "LLM_STRUCTURED_OUTPUT_METHOD": "json_mode",
            },
            "json_mode is not supported by anthropic",
        ),
        ({"LLM_STRUCTURED_OUTPUT_METHOD": "guess"}, "LLM_STRUCTURED_OUTPUT_METHOD"),
        ({"LLM_TIMEOUT_SECONDS": "0"}, "LLM_TIMEOUT_SECONDS"),
        ({"LLM_MAX_RETRIES": "11"}, "LLM_MAX_RETRIES"),
        ({"LLM_TEMPERATURE": "3"}, "LLM_TEMPERATURE"),
    ],
)
def test_wrong_model_settings_are_named_without_echoing_secrets(
    monkeypatch: pytest.MonkeyPatch, variables: dict[str, str], problem: str
) -> None:
    for name, value in variables.items():
        monkeypatch.setenv(name, value)

    with pytest.raises(ConfigurationError, match=problem) as raised:
        load_settings()

    assert KEY not in str(raised.value)


def test_a_local_only_model_key_works_only_in_local_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_MODEL", "openai:m")
    monkeypatch.setenv("LLM_API_KEY", "local-only-model-key")
    assert load_settings().chat_models()

    monkeypatch.setenv("DEBUG", "false")

    with pytest.raises(ConfigurationError, match="LLM_API_KEY: a local-only- value works only"):
        load_settings()
