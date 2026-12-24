import os

AMBIENT_AI_VARIABLE_PREFIXES = (
    "ANTHROPIC_",
    "GEMINI_",
    "GOOGLE_",
    "GROQ_",
    "LANGCHAIN_",
    "LANGSMITH_",
    "OLLAMA_",
    "OPENAI_",
    "OPENROUTER_",
)


def forget_ambient_ai_variables() -> None:
    """Leave LLM_* as the only source of keys and addresses, and tracing off."""
    for name in [name for name in os.environ if name.startswith(AMBIENT_AI_VARIABLE_PREFIXES)]:
        del os.environ[name]
