"""What a resume that is made here says, in the order it says it."""

from collections.abc import Iterator
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Part(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class ContactDetail(_Part):
    text: str = Field(repr=False, min_length=1)
    address: str | None = Field(default=None, repr=False)


class ResumeEntry(_Part):
    """A job or a course."""

    title: str = Field(repr=False, min_length=1)
    details: tuple[str, ...] = Field(default=(), repr=False)
    period: str | None = Field(default=None, repr=False)
    points: tuple[str, ...] = Field(default=(), repr=False)


class EntrySection(_Part):
    kind: Literal["entries"] = "entries"
    heading: str
    entries: tuple[ResumeEntry, ...] = Field(min_length=1)


class ListSection(_Part):
    """Short names that share their lines, or longer ones with a line each."""

    kind: Literal["list"] = "list"
    heading: str
    items: tuple[str, ...] = Field(repr=False, min_length=1)
    in_one_line: bool


class ResumeDocument(_Part):
    name: str = Field(repr=False, min_length=1)
    contact: tuple[ContactDetail, ...] = Field(repr=False, min_length=1)
    sections: tuple[EntrySection | ListSection, ...]
    paper: Literal["letter", "a4"]

    def texts(self) -> Iterator[str]:
        """Everything it says, in reading order."""
        yield self.name
        yield from (detail.text for detail in self.contact)
        for section in self.sections:
            yield section.heading
            if isinstance(section, ListSection):
                yield from section.items
                continue
            for entry in section.entries:
                yield entry.title
                yield from entry.details
                if entry.period:
                    yield entry.period
                yield from entry.points
