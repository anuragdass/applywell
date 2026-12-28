import re
import unicodedata
from collections.abc import Iterator, Mapping
from enum import StrEnum
from typing import Final, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from applywell.schemas.resume_facts import CheckedResume, DroppedFact, UnusedLines
from applywell.schemas.resumes import ResumeFormat, ResumeProblem

FILE_NAME_MAX_LENGTH = 200
_MEDIA_TYPES: Final[Mapping[ResumeFormat, str]] = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
DEFAULT_FILE_STEM = "resume"
_LONGEST_KEPT_EXTENSION = 10
_PATH_SEPARATOR = re.compile(r"[/\\]")
_DIRECTION_CONTROLS = frozenset(
    "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)
_UNSTORABLE_CATEGORIES = frozenset({"Cc", "Cs", "Zl", "Zp"})
# Postgres holds neither a null character nor half a surrogate pair, in text or in JSON.
_UNSTORABLE_TEXT = re.compile("[\x00\ud800-\udfff]")


class ResumeState(StrEnum):
    WAITING = "waiting"
    BEING_READ = "being_read"
    READ = "read"
    FAILED = "failed"


class ReadingFailure(StrEnum):
    TOO_LONG_FOR_AI = "too_long_for_ai"
    NO_FACTS_FOUND = "no_facts_found"
    AI_UNUSABLE = "ai_unusable"
    INTERRUPTED_TOO_OFTEN = "interrupted_too_often"
    READING_TIMED_OUT = "reading_timed_out"
    INTERNAL_ERROR = "internal_error"


class ReadAgainOutcome(StrEnum):
    QUEUED = "queued"
    UNCHANGED = "unchanged"
    OUTDATED = "outdated"
    REPLACED = "replaced"
    REMOVED = "removed"


type ResumeFailure = ResumeProblem | ReadingFailure

RESUME_FAILURES: tuple[ResumeFailure, ...] = (*ResumeProblem, *ReadingFailure)


class StoredResumeModel(BaseModel):
    model_config = ConfigDict(
        from_attributes=True, frozen=True, extra="forbid", hide_input_in_errors=True
    )


class NewResume(StoredResumeModel):
    format: ResumeFormat
    file_name: str = Field(repr=False)
    content: bytes = Field(repr=False, min_length=1)

    @field_validator("file_name")
    @classmethod
    def keep_only_a_safe_name(cls, name: str, info: ValidationInfo) -> str:
        kind = info.data.get("format")
        fallback = DEFAULT_FILE_STEM if kind is None else f"{DEFAULT_FILE_STEM}.{kind}"
        return safe_file_name(name) or fallback


class ResumeSummary(StoredResumeModel):
    id: UUID
    file_name: str = Field(repr=False)
    format: ResumeFormat
    size_bytes: int = Field(gt=0)
    uploaded_at: AwareDatetime
    state: ResumeState
    failure: ResumeFailure | None

    @model_validator(mode="after")
    def require_a_reason_for_a_failure_only(self) -> Self:
        if (self.state is ResumeState.FAILED) != (self.failure is not None):
            raise ValueError("a failed reading has a reason and no other state has one")
        return self

    @property
    def is_unfinished(self) -> bool:
        return self.state in (ResumeState.WAITING, ResumeState.BEING_READ)

    @property
    def is_scan(self) -> bool:
        """A file whose words can only be read from pictures of its pages."""
        return self.failure is ResumeProblem.NO_TEXT and self.format == "pdf"

    @property
    def can_be_read_again(self) -> bool:
        """Not when the file itself cannot be read: another file is needed then."""
        return self.state is ResumeState.READ or isinstance(self.failure, ReadingFailure)


class ResumeFile(StoredResumeModel):
    file_name: str = Field(repr=False)
    format: ResumeFormat
    content: bytes = Field(repr=False)

    @property
    def media_type(self) -> str:
        return _MEDIA_TYPES[self.format]


class ResumeReading(StoredResumeModel):
    text: str = Field(repr=False, min_length=1)
    facts: CheckedResume = Field(repr=False)

    @model_validator(mode="after")
    def require_what_the_database_can_hold(self) -> Self:
        for value in _strings((self.text, self.facts.model_dump())):
            if _UNSTORABLE_TEXT.search(value):
                raise ValueError("the text holds a character that cannot be stored")
        return self


class LeftOutOfReading(StoredResumeModel):
    """What a finished reading could not keep, with the text that its line numbers count."""

    text: str = Field(repr=False)
    dropped: tuple[DroppedFact, ...]
    unused_lines: tuple[UnusedLines, ...]
    from_pictures: bool


class ReadingWait(StoredResumeModel):
    """How long a resume waits without an attempt spent: longer the longer it has been asked for."""

    shortest_seconds: float = Field(default=0, ge=0)
    longest_seconds: float = Field(default=0, ge=0)
    stated_seconds: float = Field(default=0, ge=0)
    stretch: float = Field(default=1, ge=1)


class ResumeClaim(StoredResumeModel):
    resume_id: UUID
    account_id: UUID
    leased_until: AwareDatetime
    attempt: int = Field(ge=1)


def safe_file_name(name: str) -> str:
    last_part = _PATH_SEPARATOR.split(name)[-1]
    kept = "".join(
        character
        for character in last_part
        if character not in _DIRECTION_CONTROLS
        and unicodedata.category(character) not in _UNSTORABLE_CATEGORIES
    ).strip()
    if any(character.isprintable() and character not in " ." for character in kept):
        return _shortened(kept)
    return ""


def _strings(value: object) -> Iterator[str]:
    match value:
        case str():
            yield value
        case dict():
            for item in value.values():
                yield from _strings(item)
        case tuple() | list():
            for item in value:
                yield from _strings(item)


def _shortened(name: str) -> str:
    if len(name) <= FILE_NAME_MAX_LENGTH:
        return name
    stem, dot, extension = name.rpartition(".")
    if not dot or len(extension) > _LONGEST_KEPT_EXTENSION:
        return name[:FILE_NAME_MAX_LENGTH].rstrip()
    return f"{stem[: FILE_NAME_MAX_LENGTH - len(extension) - 1]}.{extension}"
