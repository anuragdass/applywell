import unicodedata
from enum import StrEnum
from typing import Annotated
from uuid import UUID

from email_validator import validate_email
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    SecretBytes,
    SecretStr,
    StringConstraints,
    field_validator,
)

EMAIL_MAX_LENGTH = 254


def _canonical_email(value: str) -> str:
    composed = unicodedata.normalize("NFC", value)
    if any(unicodedata.category(character) == "Cc" for character in composed):
        raise ValueError("an email address has no control characters")
    return composed


type EmailAddress = Annotated[
    str,
    StringConstraints(strip_whitespace=True),
    AfterValidator(_canonical_email),
    Field(min_length=1, max_length=EMAIL_MAX_LENGTH),
]


class AccountModel(BaseModel):
    model_config = ConfigDict(
        from_attributes=True, frozen=True, extra="forbid", hide_input_in_errors=True
    )


class AccountEmail(AccountModel):
    email: EmailAddress = Field(repr=False)


class Credentials(AccountEmail):
    password: SecretStr


class SignUp(Credentials):
    @field_validator("email")
    @classmethod
    def require_an_address(cls, email: str) -> str:
        validate_email(email, check_deliverability=False)
        return email


class AccessForm(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    email: str = Field(default="", repr=False)
    password: SecretStr = SecretStr("")


class SignUpForm(AccessForm):
    setup_code: str = Field(default="", repr=False)


class NewAccount(AccountEmail):
    password_hash: SecretStr


class Account(AccountModel):
    id: UUID
    email: str = Field(repr=False)
    email_verified_at: AwareDatetime | None
    created_at: AwareDatetime


class PasswordAccount(AccountModel):
    account: Account
    password_hash: SecretStr


class AccountSession(AccountModel):
    id: UUID
    account_id: UUID
    created_at: AwareDatetime
    expires_at: AwareDatetime


class LiveSession(AccountModel):
    session: AccountSession
    account: Account


class SecretToken(AccountModel):
    token: SecretStr
    token_hash: SecretBytes


class SignedIn(AccountModel):
    account: Account
    session: AccountSession
    token: SecretStr


class PasswordProblem(StrEnum):
    TOO_SHORT = "too_short"
    TOO_LONG = "too_long"
    COMMON = "common"
    MATCHES_EMAIL = "matches_email"
