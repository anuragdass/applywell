import pytest

from applywell.config import Settings


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch, required_environment: None) -> Settings:
    monkeypatch.setenv("LLM_MODEL", "groq:openai/gpt-oss-120b")
    monkeypatch.setenv("LLM_API_KEY", "a-key")
    monkeypatch.setenv("LLM_MAX_RETRIES", "0")
    return Settings()
