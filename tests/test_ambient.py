import os
import subprocess
import sys

import pytest

from applywell.ambient import AMBIENT_AI_VARIABLE_PREFIXES, forget_ambient_ai_variables
from tests.clients.model_server import model_server
from tests.conftest import ROOT

MODEL_BUILT_INSIDE_A_STEP = """
import asyncio

from langchain_core.runnables import RunnableLambda
from pydantic import BaseModel

from applywell.startup import settings_or_exit

settings = settings_or_exit()


class Job(BaseModel):
    title: str


async def step(prompt: str) -> Job:
    from applywell.clients.chat_model import structured_model

    return await structured_model(settings, Job).ainvoke(prompt)


print(asyncio.run(RunnableLambda(step).ainvoke("the private words")).title)
"""


def test_every_variable_of_a_provider_or_tracer_is_forgotten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = dict(os.environ)
    for prefix in AMBIENT_AI_VARIABLE_PREFIXES:
        monkeypatch.setenv(f"{prefix}ANYTHING", "value")
    monkeypatch.setenv("LLM_MODEL", "ollama:llama")

    forget_ambient_ai_variables()

    assert not any(name.startswith(AMBIENT_AI_VARIABLE_PREFIXES) for name in os.environ)
    assert os.environ["LLM_MODEL"] == "ollama:llama"
    os.environ.update(before)


@pytest.mark.usefixtures("required_environment")
def test_a_process_started_with_tracing_on_sends_the_prompt_only_to_the_model() -> None:
    with model_server() as model, model_server() as other:
        variables = {
            "LLM_MODEL": "ollama:llama",
            "LLM_BASE_URL": model.url,
            "OLLAMA_API_KEY": "stray",
        }
        for prefix in ("LANGSMITH", "LANGCHAIN"):
            variables |= {
                f"{prefix}_TRACING": "true",
                f"{prefix}_TRACING_V2": "true",
                f"{prefix}_API_KEY": "stray",
                f"{prefix}_ENDPOINT": other.url,
            }

        result = subprocess.run(  # noqa: S603
            [sys.executable, "-c", MODEL_BUILT_INSIDE_A_STEP],
            env=os.environ | variables,
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )

        assert result.stdout.strip() == "Baker"
        assert [request.path for request in model.requests] == ["/api/chat"]
        assert model.requests[0].credentials == {}
        assert other.requests == []
