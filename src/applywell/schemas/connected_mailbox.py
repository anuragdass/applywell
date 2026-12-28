"""The mailbox of a person that emails to recruiters are sent from."""

import re
from typing import Annotated, Final, Literal

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, SecretStr

from applywell.schemas.mail import EmailAddress

HOST_MAX_LENGTH: Final = 253
_LABEL: Final = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
# The last part of a name starts with a letter, which leaves out every way to write an IP address.
_SERVER_NAME: Final = re.compile(rf"({_LABEL}\.)+[a-z]([a-z0-9-]{{0,61}}[a-z0-9])?")
_ENCRYPTED_FROM_THE_START: Final = 465

type MailPort = Literal[465, 587]
"""Both are always encrypted: 465 from the start, 587 before anything is said."""
type SignInProblem = Literal[
    "unknown_server", "private_server", "no_answer", "not_secure", "refused", "not_possible"
]


def _server_name(value: str) -> str:
    name = value.strip().lower().removesuffix(".")
    if len(name) > HOST_MAX_LENGTH or not _SERVER_NAME.fullmatch(name):
        raise ValueError("is not the name of a server")
    return name


class MailboxModel(BaseModel):
    model_config = ConfigDict(
        frozen=True, extra="forbid", from_attributes=True, hide_input_in_errors=True
    )


class MailServer(MailboxModel):
    host: Annotated[str, AfterValidator(_server_name)]
    port: MailPort

    @property
    def encrypted_from_the_start(self) -> bool:
        return self.port == _ENCRYPTED_FROM_THE_START


class MailboxSignIn(MailboxModel):
    address: EmailAddress = Field(repr=False)
    server: MailServer
    app_password: SecretStr = Field(min_length=1, max_length=200)


class ConnectedMailbox(MailboxModel):
    address: EmailAddress = Field(repr=False)
    server: MailServer
    connected_at: AwareDatetime
    sends_automatically: bool = False
    """Whether emails go out without the person having approved each."""


GMAIL: Final = MailServer(host="smtp.gmail.com", port=465)
