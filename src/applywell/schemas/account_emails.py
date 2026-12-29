"""Emails about an account, and the links in them."""

from datetime import timedelta
from typing import Final, Literal, get_args
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretBytes

type LinkPurpose = Literal["confirm_address", "reset_password", "change_address"]
type AccountEmailKind = Literal[
    "confirm_address",
    "reset_password",
    "change_address",
    "address_changed",
    "already_registered",
    "applications_wait",
]

LINK_PURPOSES: Final[tuple[LinkPurpose, ...]] = get_args(LinkPurpose.__value__)
ACCOUNT_EMAIL_KINDS: Final[tuple[AccountEmailKind, ...]] = get_args(AccountEmailKind.__value__)


class NewLink(BaseModel):
    model_config = ConfigDict(frozen=True)

    account_id: UUID
    purpose: LinkPurpose
    token_hash: SecretBytes
    lifetime: timedelta
    new_email: str | None = Field(default=None, repr=False)


class AccountEmailClaim(BaseModel):
    model_config = ConfigDict(frozen=True, from_attributes=True, hide_input_in_errors=True)

    id: UUID
    account_id: UUID
    recipient: str = Field(repr=False)
    kind: AccountEmailKind
    due_at: AwareDatetime
    claimed_at: AwareDatetime
    leased_until: AwareDatetime
    attempt: int = Field(ge=1)
