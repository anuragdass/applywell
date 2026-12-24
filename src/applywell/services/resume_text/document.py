from dataclasses import dataclass

from applywell.schemas.resumes import ResumeFormat


@dataclass(frozen=True)
class Document:
    format: ResumeFormat
    body: str
    links: tuple[str, ...]
    page_count: int | None
