from applywell.schemas.resume_facts import DroppedFact


class ResumeTooLongError(Exception):
    """The resume does not fit in one model call. Nothing was sent to the model."""

    def __init__(self, size_bytes: int, max_bytes: int) -> None:
        super().__init__(
            f"The resume text has {size_bytes} bytes; at most {max_bytes} can be read in one call"
        )
        self.size_bytes = size_bytes
        self.max_bytes = max_bytes


class NoFactsFoundError(Exception):
    """The model's answer held nothing that the resume text proves."""

    def __init__(self, dropped: tuple[DroppedFact, ...], instructions_found: bool) -> None:
        super().__init__(f"No fact of the resume could be read; {len(dropped)} were refused")
        self.dropped = dropped
        self.instructions_found = instructions_found
