"""Whom to write to about a job, and where that address was found."""

from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from applywell.schemas.mail import EmailAddress

type ContactSource = Literal["post", "lookup", "person"]
"""The job post itself, a service that lists published addresses, or the person who applied."""

CONTACT_NAME_MAX_LENGTH: Final = 100
SHOWN_WORDS_MAX_LENGTH: Final = 300


class RecruiterContact(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    address: EmailAddress = Field(repr=False)
    source: ContactSource
    first_name: str | None = Field(default=None, max_length=CONTACT_NAME_MAX_LENGTH, repr=False)
    shown: str = Field(default="", max_length=SHOWN_WORDS_MAX_LENGTH, repr=False)
    """The words of the post around it, or what the service says the person does."""
    page: str | None = Field(default=None, max_length=2000, repr=False)
    """The public page that the service found it on."""
