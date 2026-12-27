from datetime import timedelta
from uuid import UUID

from pydantic import SecretBytes
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.deletes import delete_backlog
from applywell.db.models import AccountRecord, AccountSessionRecord
from applywell.schemas.accounts import Account, AccountSession, LiveSession


class SessionTokenExistsError(Exception):
    pass


async def create_session(
    session: AsyncSession, account_id: UUID, token_hash: SecretBytes, lifetime: timedelta
) -> AccountSession:
    # A unique violation would put the token hash in the error and the database log.
    record = await session.scalar(
        insert(AccountSessionRecord)
        .values(
            account_id=account_id,
            token_hash=token_hash.get_secret_value(),
            expires_at=func.now() + lifetime,
        )
        .on_conflict_do_nothing(index_elements=[AccountSessionRecord.token_hash])
        .returning(AccountSessionRecord)
    )
    if record is None:
        raise SessionTokenExistsError("a session with this token already exists")
    return AccountSession.model_validate(record)


async def find_live_session(session: AsyncSession, token_hash: SecretBytes) -> LiveSession | None:
    result = await session.execute(
        select(AccountSessionRecord, AccountRecord)
        .join(AccountRecord, AccountRecord.id == AccountSessionRecord.account_id)
        .where(
            AccountSessionRecord.token_hash == token_hash.get_secret_value(),
            AccountSessionRecord.expires_at > func.now(),
        )
    )
    row = result.one_or_none()
    if row is None:
        return None
    session_record, account_record = row
    return LiveSession(
        session=AccountSession.model_validate(session_record),
        account=Account.model_validate(account_record),
    )


async def is_live_session(session: AsyncSession, sought: AccountSession) -> bool:
    found = await session.scalar(
        select(AccountSessionRecord.id).where(
            AccountSessionRecord.id == sought.id,
            AccountSessionRecord.account_id == sought.account_id,
            AccountSessionRecord.expires_at > func.now(),
        )
    )
    return found is not None


async def hold_live_session(session: AsyncSession, sought: AccountSession) -> bool:
    """Whether the session is live; ending it then waits for this transaction."""
    found = await session.scalar(
        select(AccountSessionRecord.id)
        .where(
            AccountSessionRecord.id == sought.id,
            AccountSessionRecord.account_id == sought.account_id,
            AccountSessionRecord.expires_at > func.now(),
        )
        .with_for_update(read=True, key_share=True)
    )
    return found is not None


async def end_session(session: AsyncSession, session_id: UUID) -> None:
    await session.execute(delete(AccountSessionRecord).where(AccountSessionRecord.id == session_id))


async def end_account_sessions(
    session: AsyncSession, account_id: UUID, *, keep: UUID | None = None
) -> None:
    await session.execute(
        delete(AccountSessionRecord).where(
            AccountSessionRecord.account_id == account_id,
            AccountSessionRecord.id.is_distinct_from(keep),
        )
    )


async def delete_expired_sessions(session: AsyncSession) -> None:
    # Waiting for a locked row here can deadlock with the ending of an account's sessions.
    unlocked_expired = (
        select(AccountSessionRecord.id)
        .where(AccountSessionRecord.expires_at <= func.now())
        .with_for_update(skip_locked=True)
    )
    await session.execute(
        delete_backlog(AccountSessionRecord).where(AccountSessionRecord.id.in_(unlocked_expired))
    )
