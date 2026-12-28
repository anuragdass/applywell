import logging
from datetime import timedelta
from uuid import UUID

from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.account_emails import plan_account_email
from applywell.db.account_sessions import (
    create_session,
    end_account_sessions,
    end_session,
    find_live_session,
    is_live_session,
)
from applywell.db.accounts import (
    AccountExistsError,
    AccountNotFoundError,
    any_account_exists,
    any_confirmed_account_exists,
    create_account,
    find_account,
    find_password_account,
    lock_account,
    lock_account_creation,
    lock_out_sign_ins,
    lock_password_credential,
    replace_password_hash,
    stored_email,
)
from applywell.db.connection import DATABASE_UNAVAILABLE, Database
from applywell.db.push_subscriptions import delete_account_subscriptions, delete_subscription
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
    normalised_password,
    spend_verification_time,
    verify_password,
)
from applywell.services.secret_tokens import hash_token, new_secret_token

# The second attempt is for a hash that another sign-in renewed after it was verified here.
VERIFICATION_ATTEMPTS = 2
_RENEWAL_FAILURES: tuple[type[Exception], ...] = (
    PasswordHashingUnavailableError,
    *DATABASE_UNAVAILABLE,
)

logger = logging.getLogger(__name__)


class InvalidCredentialsError(Exception):
    def __init__(self) -> None:
        super().__init__("the email address or the password is wrong")


class AddressNotConfirmedError(Exception):
    def __init__(self) -> None:
        super().__init__("the email address of the account is not confirmed")


class SignUpClosedError(Exception):
    def __init__(self) -> None:
        super().__init__("an account already exists, so no other can be created")


class WrongCurrentPasswordError(Exception):
    def __init__(self) -> None:
        super().__init__("the current password is wrong")


class UnchangedPasswordError(Exception):
    def __init__(self) -> None:
        super().__init__("the new password is the current one")


class SessionEndedError(Exception):
    def __init__(self) -> None:
        super().__init__("the session or its account no longer exists")


class AccountService:
    def __init__(
        self,
        database: Database,
        session_lifetime: timedelta,
        *,
        open_sign_up: bool,
        confirmed_addresses_only: bool = False,
    ) -> None:
        self._database = database
        self._session_lifetime = session_lifetime
        self._open_sign_up = open_sign_up
        self._confirmed_addresses_only = confirmed_addresses_only

    async def has_accounts(self) -> bool:
        async with self._database.unit_of_work() as session:
            return await any_account_exists(session)

    async def sign_up_open(self) -> bool:
        async with self._database.unit_of_work() as session:
            return await self._may_sign_up(session)

    async def stored_email(self, sought: AccountEmail) -> str:
        async with self._database.unit_of_work() as session:
            return await stored_email(session, sought)

    async def register(self, credentials: Credentials) -> SignedIn:
        new_account = await self._new_account(credentials)
        async with self._database.unit_of_work() as session:
            await self._require_open_sign_up(session)
            account = await create_account(session, new_account)
            return await self.start_session(session, account)

    async def register_unconfirmed(self, credentials: Credentials) -> None:
        """Only the emails it leads to say whether the address already had an account."""
        new_account = await self._new_account(credentials)
        async with self._database.unit_of_work() as session:
            await self._require_open_sign_up(session)
            try:
                account = await create_account(session, new_account)
            except AccountExistsError:
                account = await self._existing_account(session, credentials)
            confirmed = account.email_verified_at is not None
            await plan_account_email(
                session, account.id, "already_registered" if confirmed else "confirm_address"
            )

    async def authenticate(self, credentials: Credentials) -> SignedIn:
        for _ in range(VERIFICATION_ATTEMPTS):
            verified = await self.verify(credentials)
            if not self._may_enter(verified.account):
                raise AddressNotConfirmedError
            if signed_in := await self._start_session_if_unchanged(verified):
                await self._renew_outdated_hash(verified, credentials.password)
                return signed_in
        raise InvalidCredentialsError

    async def find_session(self, token: SecretStr) -> LiveSession | None:
        async with self._database.unit_of_work() as session:
            found = await find_live_session(session, hash_token(token))
        return found if found and self._may_enter(found.account) else None

    async def end_session(self, session_id: UUID, browser: UUID | None) -> None:
        """Ends it together with the alerts of the browser that is signing out."""
        async with self._database.unit_of_work() as session:
            # The session first: a browser turning alerts on holds it until it has written.
            await end_session(session, session_id)
            if browser:
                await delete_subscription(session, browser)

    async def check_own_password(self, signed_in: LiveSession, password: SecretStr) -> SecretStr:
        """The stored hash that the password belongs to."""
        try:
            verified = await self.verify(
                Credentials(email=signed_in.account.email, password=password)
            )
        except InvalidCredentialsError:
            raise WrongCurrentPasswordError from None
        return verified.password_hash

    async def change_password(
        self,
        signed_in: LiveSession,
        current_password: SecretStr,
        new_password: SecretStr,
        *,
        browser: UUID | None,
    ) -> None:
        """Also ends every other session, and the alerts of every other browser."""
        check_new_password(signed_in.account.email, new_password)
        for _ in range(VERIFICATION_ATTEMPTS):
            verified_hash = await self._verify_current(signed_in, current_password, new_password)
            if normalised_password(new_password) == normalised_password(current_password):
                raise UnchangedPasswordError
            new_hash = await hash_password(new_password)
            if await self._change_if_unchanged(signed_in, verified_hash, new_hash, browser):
                return
        raise WrongCurrentPasswordError

    async def end_other_sessions(self, signed_in: LiveSession, *, browser: UUID | None) -> None:
        """Ends them together with the alerts of every other browser."""
        async with self._database.unit_of_work() as session:
            await lock_out_sign_ins(session, signed_in.account.id)
            await self.require_live_session(session, signed_in)
            await self._end_others(session, signed_in, browser)

    def _may_enter(self, account: Account) -> bool:
        return account.email_verified_at is not None or not self._confirmed_addresses_only

    async def _new_account(self, credentials: Credentials) -> NewAccount:
        if not await self.sign_up_open():
            raise SignUpClosedError
        check_new_password(credentials.email, credentials.password)
        return NewAccount(
            email=credentials.email, password_hash=await hash_password(credentials.password)
        )

    async def _require_open_sign_up(self, session: AsyncSession) -> None:
        if not self._open_sign_up:
            await lock_account_creation(session)
        if not await self._may_sign_up(session):
            raise SignUpClosedError

    async def _may_sign_up(self, session: AsyncSession) -> bool:
        if self._open_sign_up:
            return True
        # Someone who mistyped their address could otherwise never create the only account.
        if self._confirmed_addresses_only:
            return not await any_confirmed_account_exists(session)
        return not await any_account_exists(session)

    async def _existing_account(self, session: AsyncSession, sought: AccountEmail) -> Account:
        found = await find_account(session, sought)
        if found is None:
            raise AccountNotFoundError("the account was deleted meanwhile")
        return found

    async def _end_others(
        self, session: AsyncSession, signed_in: LiveSession, browser: UUID | None
    ) -> None:
        account_id = signed_in.account.id
        # The sessions first: a browser turning alerts on holds its own until it has written.
        await end_account_sessions(session, account_id, keep=signed_in.session.id)
        await delete_account_subscriptions(session, account_id, keep=browser)

    async def _verify_current(
        self, signed_in: LiveSession, current_password: SecretStr, new_password: SecretStr
    ) -> SecretStr:
        async with self._database.unit_of_work() as session:
            await self.require_live_session(session, signed_in)
            found = await find_password_account(
                session, AccountEmail(email=signed_in.account.email)
            )
        if found is None:
            raise SessionEndedError
        try:
            if await verify_password(found.password_hash, current_password):
                return found.password_hash
        except PasswordTooLongError:
            raise WrongCurrentPasswordError from None
        # A form sent twice arrives again after its first change.
        if await verify_password(found.password_hash, new_password):
            raise UnchangedPasswordError
        raise WrongCurrentPasswordError

    async def _change_if_unchanged(
        self,
        signed_in: LiveSession,
        verified_hash: SecretStr,
        new_hash: SecretStr,
        browser: UUID | None,
    ) -> bool:
        account_id = signed_in.account.id
        async with self._database.unit_of_work() as session:
            # The account, the hash, then the sessions: any other order can deadlock a deletion.
            await lock_account(session, account_id)
            if not await replace_password_hash(
                session, account_id, verified_hash=verified_hash, new_hash=new_hash
            ):
                return False
            await self.require_live_session(session, signed_in)
            await self._end_others(session, signed_in, browser)
        return True

    async def require_live_session(self, session: AsyncSession, signed_in: LiveSession) -> None:
        if not await is_live_session(session, signed_in.session):
            raise SessionEndedError

    async def verify(self, credentials: Credentials) -> PasswordAccount:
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

    async def start_session(self, session: AsyncSession, account: Account) -> SignedIn:
        token = new_secret_token()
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
            return await self.start_session(session, verified.account)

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
