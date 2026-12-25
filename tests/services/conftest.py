import pytest
from langchain_core.messages import AIMessage

from applywell.clients import chat_model
from applywell.clients.chat_model import CandidateModel
from applywell.config import Settings
from applywell.schemas.llm import ModelChoice, Provider
from tests.services.resume_facts.fake_model import FakeModel, UseModel


@pytest.fixture
def use_model(monkeypatch: pytest.MonkeyPatch) -> UseModel:
    def use(*replies: AIMessage, failure: Exception | None = None) -> FakeModel:
        model = FakeModel(messages=iter(replies), failure=failure)

        def build(
            settings: Settings, choice: ModelChoice, default_temperature: float | None
        ) -> CandidateModel:
            return CandidateModel(model, Provider.GROQ)

        monkeypatch.setattr(chat_model, "build_chat_model", build)
        return model

    return use
