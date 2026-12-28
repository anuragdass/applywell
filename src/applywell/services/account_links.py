"""What a person can do with a link that was sent to the address of an account."""

from pydantic import SecretStr

from applywell.db.account_emails import emails_are_failing, plan_account_email
from applywell.db.account_links import end_links, find_linked_account, use_link
from applywell.db.account_sessions import end_account_sessions
from applywell.db.accounts import (
    confirm_address,
    find_account,
    lock_account,
    lock_password_credential,
    set_password_hash,
)
from applywell.db.connection import Database
from applywell.db.push_subscriptions import delete_account_subscriptions
from applywell.schemas.account_emails import LinkPurpose
from applywell.schemas.accounts import Account, AccountEmail, Credentials, SignedIn
from applywell.services.accounts import AccountService, InvalidCredentialsError
from applywell.services.password_rules import check_new_password
from applywell.services.passwords import hash_password
from applywell.services.secret_tokens import hash_token


class LinkNotUsableError(Exception):
    def __init__(self) -> None:
        super().__init__("the link is unknown, used or expired")


class AccountLinks:
    def __init__(self, database: Database, accounts: AccountService) -> None:
        self._database = database
        self._accounts = accounts

    async def request(self, sought: AccountEmail, purpose: LinkPurpose) -> None:
        """Says nothing about whether the address has an account, or needs the link."""
        async with self._database.unit_of_work() as session:
            account = await find_account(session, sought)
            if account is None:
                return
            if purpose == "confirm_address" and account.email_verified_at is not None:
                await plan_account_email(session, account.id, "already_registered")
            else:
                await plan_account_email(session, account.id, purpose)

    async def emails_are_failing(self) -> bool:
        async with self._database.unit_of_work() as session:
            return await emails_are_failing(session)

    async def account_of(self, token: SecretStr, purpose: LinkPurpose) -> Account:
        async with self._database.unit_of_work() as session:
            account = await find_linked_account(session, purpose, hash_token(token))
        if account is None:
            raise LinkNotUsableError
        return account

    async def confirm(self, token: SecretStr, password: SecretStr) -> SignedIn:
        """The password shows that whoever opened the link also created the account."""
        account = await self.account_of(token, "confirm_address")
        verified = await self._accounts.verify(Credentials(email=account.email, password=password))
        async with self._database.unit_of_work() as session:
            if not await lock_password_credential(session, account.id, verified.password_hash):
                raise InvalidCredentialsError
            if not await use_link(session, account.id, "confirm_address", hash_token(token)):
                raise LinkNotUsableError
            await end_links(session, account.id, "confirm_address")
            confirmed = await confirm_address(session, account.id)
            return await self._accounts.start_session(session, confirmed)

    async def reset_password(self, token: SecretStr, new_password: SecretStr) -> Account:
        """Ends every session, every alert and every other link of the account."""
        account = await self.account_of(token, "reset_password")
        check_new_password(account.email, new_password)
        new_hash = await hash_password(new_password)
        async with self._database.unit_of_work() as session:
            await lock_account(session, account.id)
            if not await use_link(session, account.id, "reset_password", hash_token(token)):
                raise LinkNotUsableError
            await set_password_hash(session, account.id, new_hash)
            await end_links(session, account.id)
            await end_account_sessions(session, account.id)
            await delete_account_subscriptions(session, account.id, keep=None)
            return await confirm_address(session, account.id)
