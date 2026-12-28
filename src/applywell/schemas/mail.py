import unicodedata
from email.utils import parseaddr
from typing import Annotated, Literal

from email_validator import validate_email
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

type SmtpSecurity = Literal["starttls", "tls", "none"]

LINE_BREAKING_CATEGORIES = frozenset({"Cc", "Cs", "Zl", "Zp"})


def refuse_line_breaks(value: str) -> str:
    if any(unicodedata.category(character) in LINE_BREAKING_CATEGORIES for character in value):
        raise ValueError("must not contain line breaks or control characters")
    return value


def normalize_address(value: str) -> str:
    try:
        result = validate_email(value, check_deliverability=False)
    except ValueError:
        # The library's own message can quote parts of the address.
        raise ValueError("is not a valid email address") from None
    return result.ascii_email or result.normalized


type EmailAddress = Annotated[str, AfterValidator(normalize_address)]
type HeaderText = Annotated[str, AfterValidator(refuse_line_breaks)]


class Mailbox(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    display_name: HeaderText = ""
    address: EmailAddress

    @property
    def domain(self) -> str:
        return validate_email(self.address, check_deliverability=False).ascii_domain


def parse_mailbox(value: str) -> Mailbox:
    display_name, address = parseaddr(refuse_line_breaks(value))
    return Mailbox(display_name=display_name, address=address)


class Attachment(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    file_name: HeaderText = Field(min_length=1, repr=False)
    media_type: str = Field(pattern=r"^[a-z]+/[a-z0-9.+-]+$")
    content: bytes = Field(min_length=1, repr=False)


class OutgoingMessage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    recipient: EmailAddress = Field(repr=False)
    subject: HeaderText = Field(min_length=1, repr=False)
    text: str = Field(min_length=1, repr=False)
    html: str | None = Field(default=None, min_length=1, repr=False)
    attachment: Attachment | None = Field(default=None, repr=False)
