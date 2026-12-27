class WithheldError(Exception):
    """Stands for an unexpected error, whose message could quote private data."""


def withheld[E: WithheldError](error: BaseException, stand_in: type[E]) -> E:
    # Raise it outside the handler, so that the error and its message are not attached as context.
    return stand_in(type(error).__name__).with_traceback(error.__traceback__)
