import logging

from applywell.clients.chat_model import (
    CutOffAnswerError,
    EmptyAnswerError,
    ModelProviderError,
)


def described(problem: Exception) -> tuple[int, str]:
    """The log level and words for a problem, without its message, which could quote a prompt."""
    kind = type(problem).__name__
    match problem:
        case CutOffAnswerError():
            return logging.WARNING, f"{kind}, see LLM_MAX_OUTPUT_TOKENS"
        case EmptyAnswerError():
            return logging.WARNING, f"{kind}, perhaps out of room: see LLM_MAX_OUTPUT_TOKENS"
        case ModelProviderError(raised_at=None):
            return logging.WARNING, f"{kind}, {problem.cause}"
        case ModelProviderError():
            return logging.ERROR, f"{kind}, {problem.cause} at {problem.raised_at}"
        case _:
            return logging.WARNING, kind
