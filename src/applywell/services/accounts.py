import logging
from datetime import timedelta
from uuid import UUID

from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.account_sessions import create_session, end_session, find_live_session
from applywell.db.accounts import (
    any_account_exists,
    create_account,
    find_password_account,
    lock_account_creation,
    lock_password_credential,
    replace_password_hash,
    stored_email,
)
from applywell.db.connection import DATABASE_UNAVAILABLE, Database
from applywell.schemas.accounts import (
    Account,
    AccountEmail,
    Credentials,
    LiveSession,
    NewAccount,
    PasswordAccount,
    SignedIn,
)
from applywell.services.password_rules import check_new_password
from applywell.services.passwords import (
    PasswordHashingUnavailableError,
    PasswordTooLongError,
    hash_password,
    needs_renewal,
    spend_verification_time,
    verify_password,
)
from applywell.services.session_tokens import hash_session_token, new_session_token

# The second attempt is for a hash that another sign-in renewed after this one verified it.
SIGN_IN_ATTEMPTS = 2
_RENEWAL_FAILURES: tuple[type[Exception], ...] = (
    PasswordHashingUnavailableError,
    *DATABASE_UNAVAILABLE,
)

logger = logging.getLogger(__name__)


class InvalidCredentialsError(Exception):
    def __init__(self) -> None:
        super().__init__("the email address or the password is wrong")


class SignUpClosedError(Exception):
    def __init__(self) -> None:
        super().__init__("an account already exists, so no other can be created")


class AccountService:
    def __init__(
        self, database: Database, session_lifetime: timedelta, *, open_sign_up: bool
    ) -> None:
        self._database = database
        self._session_lifetime = session_lifetime
        self._open_sign_up = open_sign_up

    async def has_accounts(self) -> bool:
        async with self._database.unit_of_work() as session:
            return await any_account_exists(session)

    async def sign_up_open(self) -> bool:
        return self._open_sign_up or not await self.has_accounts()

    async def stored_email(self, sought: AccountEmail) -> str:
        async with self._database.unit_of_work() as session:
            return await stored_email(session, sought)

    async def register(self, credentials: Credentials) -> SignedIn:
        if not await self.sign_up_open():
            raise SignUpClosedError
        check_new_password(credentials.email, credentials.password)
        new_account = NewAccount(
            email=credentials.email, password_hash=await hash_password(credentials.password)
        )
        async with self._database.unit_of_work() as session:
            if not self._open_sign_up:
                await lock_account_creation(session)
                if await any_account_exists(session):
                    raise SignUpClosedError
            account = await create_account(session, new_account)
            return await self._start_session(session, account)

    async def authenticate(self, credentials: Credentials) -> SignedIn:
        for _ in range(SIGN_IN_ATTEMPTS):
            verified = await self._verify(credentials)
            if signed_in := await self._start_session_if_unchanged(verified):
                await self._renew_outdated_hash(verified, credentials.password)
                return signed_in
        raise InvalidCredentialsError

    async def find_session(self, token: SecretStr) -> LiveSession | None:
        async with self._database.unit_of_work() as session:
            return await find_live_session(session, hash_session_token(token))

    async def end_session(self, session_id: UUID) -> None:
        async with self._database.unit_of_work() as session:
            await end_session(session, session_id)

    async def _verify(self, credentials: Credentials) -> PasswordAccount:
        async with self._database.unit_of_work() as session:
            found = await find_password_account(session, credentials)
        try:
            if found is None:
                await spend_verification_time(credentials.password)
            elif await verify_password(found.password_hash, credentials.password):
                return found
        except PasswordTooLongError:
            raise InvalidCredentialsError from None
        raise InvalidCredentialsError

    async def _start_session(self, session: AsyncSession, account: Account) -> SignedIn:
        token = new_session_token()
        started = await create_session(
            session, account.id, token.token_hash, self._session_lifetime
        )
        return SignedIn(account=account, session=started, token=token.token)

    async def _start_session_if_unchanged(self, verified: PasswordAccount) -> SignedIn | None:
        async with self._database.unit_of_work() as session:
            if not await lock_password_credential(
                session, verified.account.id, verified.password_hash
            ):
                return None
            return await self._start_session(session, verified.account)

    async def _renew_outdated_hash(self, verified: PasswordAccount, password: SecretStr) -> None:
        if not needs_renewal(verified.password_hash):
            return
        try:
            renewed_hash = await hash_password(password)
            async with self._database.unit_of_work() as session:
                await replace_password_hash(
                    session,
                    verified.account.id,
                    verified_hash=verified.password_hash,
                    new_hash=renewed_hash,
                )
        except _RENEWAL_FAILURES as error:
            logger.warning("an outdated password hash was not renewed: %s", type(error).__name__)
