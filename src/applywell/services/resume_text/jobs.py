from enum import StrEnum


class SandboxJob(StrEnum):
    """What the separate process is asked to make of a file."""

    TEXT = "text"
    PICTURES = "pictures"
