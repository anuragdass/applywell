import re
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from applywell.schemas.resumes import MEBIBYTE, ResumeLimits
from applywell.web.hidden_characters import CONTROLS, TURNS_THE_DIRECTION

KIBIBYTE = 1024
INVISIBLE = re.compile(f"[{CONTROLS}{TURNS_THE_DIRECTION}]")

type AcceptedKind = Annotated[
    str, StringConstraints(pattern=r"^(?:\.[a-z0-9]+|[a-z]+/[a-z0-9][a-z0-9.+-]*)$")
]


def shown_size(size_bytes: int) -> str:
    kilobytes = max(1, round(size_bytes / KIBIBYTE))
    if kilobytes < KIBIBYTE:
        return f"{kilobytes} KB"
    return f"{round(size_bytes / MEBIBYTE, 1):g} MB"


def shown_name(name: str) -> str:
    return INVISIBLE.sub("", name)


class FileRules(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kinds: str = Field(min_length=1)
    accept: tuple[AcceptedKind, ...] = Field(min_length=1)
    max_bytes: int = Field(ge=MEBIBYTE, multiple_of=MEBIBYTE)

    @property
    def largest(self) -> str:
        return f"{self.max_bytes // MEBIBYTE} MB"

    @property
    def hint(self) -> str:
        return f"{self.kinds}, up to {self.largest}."

    @property
    def wrong_kind(self) -> str:
        return f"The file has to be {self.kinds}."

    @property
    def too_large(self) -> str:
        return f"The file has to be {self.largest} or smaller."

    @property
    def empty(self) -> str:
        return "The file is empty."


RESUME_FILE = FileRules(
    kinds="PDF or Word (.docx)",
    accept=(
        ".pdf",
        ".docx",
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ),
    max_bytes=ResumeLimits().max_bytes,
)
