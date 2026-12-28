"""What is typed, chosen and attached on the page of an application, and what could not be."""

from datetime import date
from typing import Annotated, Literal

from pydantic import Field

from applywell.schemas.application_forms import Choice, FormModel
from applywell.schemas.jobs import ExternalId
from applywell.schemas.resume_facts import PartialDate


class TextEntry(FormModel):
    kind: Literal["text"] = "text"
    question_id: ExternalId
    text: str = Field(min_length=1, repr=False)


class TextForFileEntry(FormModel):
    """Written into the text field that a question for a file offers instead."""

    kind: Literal["text_for_file"] = "text_for_file"
    question_id: ExternalId
    text: str = Field(min_length=1, repr=False)


class DateEntry(FormModel):
    kind: Literal["date"] = "date"
    question_id: ExternalId
    day: date = Field(repr=False)


class PhoneEntry(FormModel):
    kind: Literal["phone"] = "phone"
    question_id: ExternalId
    number: str = Field(pattern=r"^\+\d+$", repr=False)


class PlaceEntry(FormModel):
    """Looked for in the list of places that the page offers: the parts of the place from the city
    to the country, each with the spellings that mean the same."""

    kind: Literal["place"] = "place"
    question_id: ExternalId
    parts: tuple[Annotated[tuple[str, ...], Field(min_length=1)], ...] = Field(
        min_length=1, repr=False
    )


class ChoiceEntry(FormModel):
    kind: Literal["choices"] = "choices"
    question_id: ExternalId
    choices: tuple[Choice, ...] = Field(min_length=1, repr=False)
    free_text: str | None = Field(default=None, min_length=1, repr=False)


class TickEntry(FormModel):
    kind: Literal["tick"] = "tick"
    question_id: ExternalId


class FileEntry(FormModel):
    kind: Literal["file"] = "file"
    question_id: ExternalId
    name: str = Field(min_length=1, repr=False)
    media_type: str
    content: bytes = Field(repr=False)


class JobRow(FormModel):
    employer: str | None = Field(repr=False)
    title: str | None = Field(repr=False)
    start: PartialDate | None = Field(repr=False)
    end: PartialDate | None = Field(repr=False)
    current: bool


class JobsEntry(FormModel):
    kind: Literal["jobs"] = "jobs"
    question_id: ExternalId
    rows: tuple[JobRow, ...] = Field(min_length=1, repr=False)


class StudyRow(FormModel):
    """Each name with the others it may have on the employer's list, the best one first."""

    schools: tuple[str, ...] = Field(repr=False)
    degrees: tuple[str, ...] = Field(repr=False)
    disciplines: tuple[str, ...] = Field(repr=False)
    start: PartialDate | None = Field(repr=False)
    end: PartialDate | None = Field(repr=False)


class StudiesEntry(FormModel):
    kind: Literal["studies"] = "studies"
    question_id: ExternalId
    rows: tuple[StudyRow, ...] = Field(min_length=1, repr=False)


type FormEntry = Annotated[
    TextEntry
    | TextForFileEntry
    | DateEntry
    | PhoneEntry
    | PlaceEntry
    | ChoiceEntry
    | TickEntry
    | FileEntry
    | JobsEntry
    | StudiesEntry,
    Field(discriminator="kind"),
]

type EntryObstacle = Literal["not_on_page", "not_offered", "too_long", "not_taken", "unanswered"]


class EntryProblem(FormModel):
    question_id: ExternalId
    obstacle: EntryObstacle
    asked: str = ""
    """The words of the page, when it asks for something that the entries do not hold."""
    offered: tuple[str, ...] = ()
    """What the page has to choose from, when what was to be chosen is not among it."""


class PageField(FormModel):
    """A field as the page shows it."""

    id: ExternalId
    label: str
    required: bool
    filled: bool
    refused: bool
    """Marked by the page as wrong or missing."""
