"""What a person types about an email to a recruiter, and what can be wrong with it."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from applywell.schemas.recruiter_contact import CONTACT_NAME_MAX_LENGTH, RecruiterContact
from applywell.schemas.recruiter_emails import BODY_MAX_LENGTH, SUBJECT_MAX_LENGTH, EmailText
from applywell.web.access_forms import NOT_AN_ADDRESS
from applywell.web.hidden_characters import clean_text

type EmailAction = Literal["write", "decline", "take_back", "left", "not_left"]
type Errors = Mapping[str, tuple[str, ...]]

_LIMITS: Final = {"subject": SUBJECT_MAX_LENGTH, "body": BODY_MAX_LENGTH}
_EMPTY: Final = {"subject": "Enter a subject.", "body": "Write a few words."}
_NAME_TOO_LONG: Final = f"Use at most {CONTACT_NAME_MAX_LENGTH} characters."


class TypedForm(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)


class EmailForm(TypedForm):
    subject: str = Field(default="", repr=False)
    body: str = Field(default="", repr=False)
    seen: str = ""
    """The email as the person saw it, before they changed the text."""


class EmailStepForm(TypedForm):
    action: EmailAction


class AddressForm(TypedForm):
    address: str = Field(default="", repr=False)
    first_name: str = Field(default="", repr=False)


@dataclass(frozen=True)
class Refused:
    errors: Errors


def read_text(form: EmailForm) -> EmailText | Refused:
    body = form.body.replace("\r\n", "\n").replace("\r", "\n")
    try:
        return EmailText(subject=form.subject.strip(), body=body.strip())
    except ValidationError as invalid:
        return Refused(
            {
                str(error["loc"][0]): (_wrong(str(error["loc"][0]), error["type"]),)
                for error in invalid.errors()
            }
        )


def read_contact(form: AddressForm) -> RecruiterContact | Refused:
    try:
        return RecruiterContact(
            address=form.address.strip(),
            source="person",
            first_name=clean_text(form.first_name) or None,
        )
    except ValidationError as invalid:
        wrong = {str(error["loc"][0]) for error in invalid.errors()}
        words = {"address": NOT_AN_ADDRESS, "first_name": _NAME_TOO_LONG}
        return Refused({name: (said,) for name, said in words.items() if name in wrong})


def _wrong(name: str, kind: str) -> str:
    match kind:
        case "string_too_short" | "too_short":
            return _EMPTY[name]
        case "string_too_long" | "too_long":
            return f"Use at most {_LIMITS[name]} characters."
        case _:
            return "This has a character that cannot be sent. Type it again."
