"""Gives an account another email address, which is also what it signs in with."""

from pydantic import SecretStr

from applywell.db.account_emails import drop_account_emails, plan_account_email
from applywell.db.account_links import end_links, find_linked_account, find_new_email, use_link
from applywell.db.accounts import (
    AccountExistsError,
    change_address,
    find_account,
    lock_account,
    lock_password_credential,
    stored_email,
)
from applywell.db.connection import Database
from applywell.db.events import publish_event
from applywell.schemas.accounts import (
    AccountEmail,
    AccountModel,
    Credentials,
    LiveSession,
    SignedIn,
)
from applywell.schemas.events import ProfileChanged
from applywell.services.account_links import LinkNotUsableError
from applywell.services.accounts import (
    AccountService,
    InvalidCredentialsError,
    WrongCurrentPasswordError,
)
from applywell.services.secret_tokens import hash_token


class SameAddressError(Exception):
    def __init__(self) -> None:
        super().__init__("the account has this address already")


class AskedChange(AccountModel):
    present: str
    new: str


class AddressChange:
    def __init__(
        self, database: Database, accounts: AccountService, *, confirmed_addresses_only: bool
    ) -> None:
        self._database = database
        self._accounts = accounts
        self._confirmed_addresses_only = confirmed_addresses_only

    async def ask(self, signed_in: LiveSession, password: SecretStr, new: AccountEmail) -> None:
        """Changes it at once where addresses are not confirmed. Elsewhere only the email it leads
        to says whether the new address is free."""
        verified_hash = await self._accounts.check_own_password(signed_in, password)
        account_id = signed_in.account.id
        async with self._database.unit_of_work() as session:
            await lock_account(session, account_id, one_at_a_time=True)
            if not await lock_password_credential(session, account_id, verified_hash):
                raise WrongCurrentPasswordError
            await self._accounts.require_live_session(session, signed_in)
            address = await stored_email(session, new)
            if address == signed_in.account.email:
                raise SameAddressError
            if not self._confirmed_addresses_only:
                await change_address(session, account_id, address, confirmed=False)
                await publish_event(session, account_id, ProfileChanged())
                return
            await drop_account_emails(session, account_id, "change_address")
            await end_links(session, account_id, "change_address")
            if other := await find_account(session, new):
                await plan_account_email(session, other.id, "already_registered")
            else:
                await plan_account_email(session, account_id, "change_address", address)

    async def asked_with(self, token: SecretStr) -> AskedChange:
        async with self._database.unit_of_work() as session:
            token_hash = hash_token(token)
            account = await find_linked_account(session, "change_address", token_hash)
            new = await find_new_email(session, token_hash)
        if account is None or new is None:
            raise LinkNotUsableError
        return AskedChange(present=account.email, new=new)

    async def confirm(self, token: SecretStr, password: SecretStr) -> SignedIn:
        """The password shows that whoever reads the new address also has the account."""
        asked = await self.asked_with(token)
        verified = await self._accounts.verify(Credentials(email=asked.present, password=password))
        account_id = verified.account.id
        async with self._database.unit_of_work() as session:
            await lock_account(session, account_id, one_at_a_time=True)
            if not await lock_password_credential(session, account_id, verified.password_hash):
                raise InvalidCredentialsError
            if not await use_link(session, account_id, "change_address", hash_token(token)):
                raise LinkNotUsableError
            # Whoever reads the former address must not get in by an older email.
            await end_links(session, account_id)
            try:
                changed = await change_address(session, account_id, asked.new, confirmed=True)
            except AccountExistsError:
                raise LinkNotUsableError from None
            await plan_account_email(session, account_id, "address_changed", asked.present)
            signed_in = await self._accounts.start_session(session, changed)
            await publish_event(session, account_id, ProfileChanged())
            return signed_in
