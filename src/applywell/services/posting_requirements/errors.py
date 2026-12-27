from applywell.clients.chat_model import InvalidModelAnswerError
from applywell.schemas.requirements import DroppedRequirement


class PostingTooLongError(Exception):
    """What could be sent of the posting does not fit in one model call. Nothing was sent."""

    def __init__(self, size_bytes: int, max_bytes: int) -> None:
        super().__init__(
            f"The posting text has {size_bytes} bytes; at most {max_bytes} can be read in one call"
        )
        self.size_bytes = size_bytes
        self.max_bytes = max_bytes


class UnsupportedLanguageError(Exception):
    """The posting is not written in English. Nothing was sent to the model."""

    def __init__(self) -> None:
        super().__init__("Only postings written in English can be read")


class TooLittleReadError(InvalidModelAnswerError):
    """The answer holds nothing, or far less than the posting plainly asks. It is not kept:
    it must never read as a posting that asks for nothing."""

    def __init__(self, dropped: tuple[DroppedRequirement, ...], instructions_found: bool) -> None:
        super().__init__(f"Too little of the posting was read; {len(dropped)} claims were refused")
        self.dropped = dropped
        self.instructions_found = instructions_found
