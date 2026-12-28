"""Emails about an account, and the links in them."""

from typing import Final, Literal, get_args
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

type LinkPurpose = Literal["confirm_address", "reset_password"]
type AccountEmailKind = Literal["confirm_address", "reset_password", "already_registered"]

LINK_PURPOSES: Final[tuple[LinkPurpose, ...]] = get_args(LinkPurpose.__value__)
ACCOUNT_EMAIL_KINDS: Final[tuple[AccountEmailKind, ...]] = get_args(AccountEmailKind.__value__)


class AccountEmailClaim(BaseModel):
    model_config = ConfigDict(frozen=True, from_attributes=True, hide_input_in_errors=True)

    id: UUID
    account_id: UUID
    recipient: str = Field(repr=False)
    kind: AccountEmailKind
    leased_until: AwareDatetime
    attempt: int = Field(ge=1)
