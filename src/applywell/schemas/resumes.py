from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

type ResumeFormat = Literal["pdf", "docx"]

MEBIBYTE = 1024 * 1024


class ResumeProblem(StrEnum):
    UNSUPPORTED_TYPE = "unsupported_type"
    LEGACY_WORD = "legacy_word"
    TOO_LARGE = "too_large"
    TOO_MANY_PAGES = "too_many_pages"
    ENCRYPTED = "encrypted"
    DAMAGED = "damaged"
    NO_TEXT = "no_text"
    TOOK_TOO_LONG = "took_too_long"


# The most text of one resume that a model can be set to read.
LARGEST_TEXT_READ_BYTES = 40_000


class ResumeLimits(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_bytes: int = Field(default=10 * MEBIBYTE, gt=0)
    max_pages: int = Field(default=20, gt=0)
    max_characters: int = Field(default=100_000, gt=0)
    max_archive_entries: int = Field(default=1000, gt=0)
    max_unpacked_bytes: int = Field(default=40 * MEBIBYTE, gt=0)
    max_xml_part_bytes: int = Field(default=8 * MEBIBYTE, gt=0)
    memory_bytes: int = Field(default=384 * MEBIBYTE, gt=0)
    timeout_seconds: float = Field(default=15, gt=0)


class UnclearPage(BaseModel):
    """A page whose stored order and whose order by place differ, both read in full."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    # Where the stored reading stands in the text of the resume.
    start: int = Field(ge=0)
    stored: str = Field(repr=False, min_length=1)
    by_place: str = Field(repr=False, min_length=1)


class ResumeText(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    format: ResumeFormat
    text: str = Field(repr=False, min_length=1)
    page_count: int | None = Field(ge=1)
    unclear_pages: tuple[UnclearPage, ...] = ()


class ResumePictures(BaseModel):
    """The pages of a resume as JPEG files, in order."""

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
        ser_json_bytes="base64",
        val_json_bytes="base64",
    )

    pages: tuple[bytes, ...] = Field(repr=False, min_length=1)


class ResumeRejection(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    problem: ResumeProblem


class ResumeFault(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    error_type: str
