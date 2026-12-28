from uuid import UUID

from pydantic import SecretBytes
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.deletes import delete_backlog
from applywell.db.models import AccountLinkRecord, AccountRecord
from applywell.schemas.account_emails import LinkPurpose, NewLink
from applywell.schemas.accounts import Account

_LINK = AccountLinkRecord


async def create_link(session: AsyncSession, link: NewLink) -> None:
    await session.execute(
        insert(_LINK).values(
            account_id=link.account_id,
            purpose=link.purpose,
            token_hash=link.token_hash.get_secret_value(),
            expires_at=func.now() + link.lifetime,
            new_email=link.new_email,
        )
    )


async def find_linked_account(
    session: AsyncSession, purpose: LinkPurpose, token_hash: SecretBytes
) -> Account | None:
    record = await session.scalar(
        select(AccountRecord)
        .join(_LINK, _LINK.account_id == AccountRecord.id)
        .where(
            _LINK.purpose == purpose,
            _LINK.token_hash == token_hash.get_secret_value(),
            _LINK.expires_at > func.now(),
        )
    )
    return None if record is None else Account.model_validate(record)


async def find_new_email(session: AsyncSession, token_hash: SecretBytes) -> str | None:
    return await session.scalar(
        select(_LINK.new_email).where(
            _LINK.token_hash == token_hash.get_secret_value(), _LINK.expires_at > func.now()
        )
    )


async def use_link(
    session: AsyncSession, account_id: UUID, purpose: LinkPurpose, token_hash: SecretBytes
) -> bool:
    """Whether the link still worked. It never does again."""
    used = await session.scalar(
        delete(_LINK)
        .where(
            _LINK.account_id == account_id,
            _LINK.purpose == purpose,
            _LINK.token_hash == token_hash.get_secret_value(),
            _LINK.expires_at > func.now(),
        )
        .returning(_LINK.id)
    )
    return used is not None


async def end_links(
    session: AsyncSession, account_id: UUID, purpose: LinkPurpose | None = None
) -> None:
    chosen = delete_backlog(_LINK).where(_LINK.account_id == account_id)
    await session.execute(chosen if purpose is None else chosen.where(_LINK.purpose == purpose))


async def delete_expired_links(session: AsyncSession) -> None:
    unlocked_expired = (
        select(_LINK.id).where(_LINK.expires_at <= func.now()).with_for_update(skip_locked=True)
    )
    await session.execute(delete_backlog(_LINK).where(_LINK.id.in_(unlocked_expired)))
