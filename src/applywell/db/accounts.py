from uuid import UUID

from pydantic import SecretStr
from sqlalchemy import Function, Update, func, literal_column, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.models import AccountRecord, PasswordCredentialRecord
from applywell.schemas.accounts import Account, AccountEmail, NewAccount, PasswordAccount

# Any number will do, as long as nothing else takes the same advisory lock.
ACCOUNT_CREATION_LOCK = 4_021_001


class AccountExistsError(Exception):
    pass


class PasswordCredentialNotFoundError(Exception):
    pass


class AccountNotFoundError(Exception):
    pass


def _stored_form(email: str) -> Function[str]:
    # Some capitals have no composed form while their lower case does, so compose after lowering.
    return func.normalize(func.lower(email), literal_column("NFC"))


async def stored_email(session: AsyncSession, sought: AccountEmail) -> str:
    return (await session.execute(select(_stored_form(sought.email)))).scalar_one()


async def lock_account_creation(session: AsyncSession) -> None:
    await session.execute(select(func.pg_advisory_xact_lock(ACCOUNT_CREATION_LOCK)))


async def any_account_exists(session: AsyncSession) -> bool:
    return bool(await session.scalar(select(select(AccountRecord.id).exists())))


async def create_account(session: AsyncSession, new_account: NewAccount) -> Account:
    # A unique violation would abort the transaction and put the address in the database log.
    record = await session.scalar(
        insert(AccountRecord)
        .values(email=_stored_form(new_account.email))
        .on_conflict_do_nothing(index_elements=[AccountRecord.email])
        .returning(AccountRecord)
    )
    if record is None:
        raise AccountExistsError("an account with this email address already exists")
    await session.execute(
        insert(PasswordCredentialRecord).values(
            account_id=record.id, password_hash=new_account.password_hash.get_secret_value()
        )
    )
    return Account.model_validate(record)


async def find_password_account(
    session: AsyncSession, sought: AccountEmail
) -> PasswordAccount | None:
    result = await session.execute(
        select(AccountRecord, PasswordCredentialRecord.password_hash)
        .join(PasswordCredentialRecord, PasswordCredentialRecord.account_id == AccountRecord.id)
        .where(AccountRecord.email == _stored_form(sought.email))
    )
    row = result.one_or_none()
    if row is None:
        return None
    record, password_hash = row
    return PasswordAccount(account=Account.model_validate(record), password_hash=password_hash)


async def lock_account(session: AsyncSession, account_id: UUID) -> bool:
    # A deletion takes the account before what belongs to it; any other order can deadlock.
    locked = await session.scalar(
        select(AccountRecord.id)
        .where(AccountRecord.id == account_id)
        .with_for_update(read=True, key_share=True)
    )
    return locked is not None


async def require_account(session: AsyncSession, account_id: UUID) -> None:
    if not await lock_account(session, account_id):
        raise AccountNotFoundError("the account no longer exists")


async def lock_password_credential(
    session: AsyncSession, account_id: UUID, password_hash: SecretStr
) -> bool:
    await lock_account(session, account_id)
    locked = await session.scalar(
        select(PasswordCredentialRecord.account_id)
        .where(
            PasswordCredentialRecord.account_id == account_id,
            PasswordCredentialRecord.password_hash == password_hash.get_secret_value(),
        )
        .with_for_update(read=True)
    )
    return locked is not None


def _password_hash_update(account_id: UUID, password_hash: SecretStr) -> Update:
    return (
        update(PasswordCredentialRecord)
        .where(PasswordCredentialRecord.account_id == account_id)
        .values(password_hash=password_hash.get_secret_value(), updated_at=func.now())
    )


async def replace_password_hash(
    session: AsyncSession, account_id: UUID, password_hash: SecretStr
) -> None:
    replaced = await session.scalar(
        _password_hash_update(account_id, password_hash).returning(
            PasswordCredentialRecord.account_id
        )
    )
    if replaced is None:
        raise PasswordCredentialNotFoundError("the account has no password to replace")


async def renew_password_hash(
    session: AsyncSession, account_id: UUID, *, verified_hash: SecretStr, renewed_hash: SecretStr
) -> bool:
    renewed = await session.scalar(
        _password_hash_update(account_id, renewed_hash)
        .where(PasswordCredentialRecord.password_hash == verified_hash.get_secret_value())
        .returning(PasswordCredentialRecord.account_id)
    )
    return renewed is not None
