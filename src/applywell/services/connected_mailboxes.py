"""Connects a person's own mailbox, which emails to recruiters are sent from."""

from uuid import UUID

from pydantic import SecretStr

from applywell.clients.personal_mail import PersonalMail
from applywell.db.accounts import lock_account, lock_password_credential
from applywell.db.connected_mailboxes import (
    find_connected_mailbox,
    find_sealed_password,
    forget_connected_mailbox,
    keep_connected_mailbox,
    send_automatically,
)
from applywell.db.connection import Database
from applywell.schemas.accounts import LiveSession
from applywell.schemas.connected_mailbox import ConnectedMailbox, MailboxSignIn
from applywell.services.accounts import AccountService, WrongCurrentPasswordError
from applywell.services.secret_storage import (
    NoEncryptionKeyError,
    SecretNotReadableError,
    SecretStorage,
)


class ConnectedMailboxes:
    def __init__(
        self,
        database: Database,
        accounts: AccountService,
        secrets: SecretStorage,
        mail: PersonalMail,
    ) -> None:
        self._database = database
        self._accounts = accounts
        self._secrets = secrets
        self._mail = mail

    @property
    def are_offered(self) -> bool:
        return self._secrets.is_available

    async def find(self, account_id: UUID) -> ConnectedMailbox | None:
        async with self._database.unit_of_work() as session:
            return await find_connected_mailbox(session, account_id)

    async def is_usable(self, account_id: UUID) -> bool:
        """False when its password was encrypted with a key that is gone."""
        async with self._database.unit_of_work() as session:
            sealed = await find_sealed_password(session, account_id)
        if sealed is None:
            return False
        try:
            self._secrets.open(sealed, "mailbox", account_id)
        except SecretNotReadableError:
            return False
        return True

    async def connect(
        self, signed_in: LiveSession, own_password: SecretStr, mailbox: MailboxSignIn
    ) -> None:
        """Only once the mail server has let the app in with it."""
        if not self.are_offered:
            raise NoEncryptionKeyError
        verified_hash = await self._accounts.check_own_password(signed_in, own_password)
        await self._mail.check_sign_in(mailbox)
        account_id = signed_in.account.id
        sealed = self._secrets.seal(mailbox.app_password, "mailbox", account_id)
        async with self._database.unit_of_work() as session:
            await lock_account(session, account_id)
            if not await lock_password_credential(session, account_id, verified_hash):
                raise WrongCurrentPasswordError
            await self._accounts.require_live_session(session, signed_in)
            await keep_connected_mailbox(session, account_id, mailbox, sealed)

    async def disconnect(self, account_id: UUID) -> None:
        async with self._database.unit_of_work() as session:
            await forget_connected_mailbox(session, account_id)

    async def send_automatically(self, account_id: UUID, *, turned_on: bool) -> bool:
        """False when no mailbox is connected."""
        async with self._database.unit_of_work() as session:
            return await send_automatically(session, account_id, turned_on=turned_on)
