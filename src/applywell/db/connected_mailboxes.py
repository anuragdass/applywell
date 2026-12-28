from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.models import ConnectedMailboxRecord
from applywell.db.recruiter_emails import withdraw_approved_emails
from applywell.schemas.connected_mailbox import ConnectedMailbox, MailboxSignIn, MailServer

_MAILBOX = ConnectedMailboxRecord


async def find_connected_mailbox(
    session: AsyncSession, account_id: UUID
) -> ConnectedMailbox | None:
    found = await session.get(_MAILBOX, account_id)
    if found is None:
        return None
    return ConnectedMailbox(
        address=found.address,
        server=MailServer.model_validate(found),
        connected_at=found.connected_at,
        sends_automatically=found.sends_automatically,
    )


async def keep_connected_mailbox(
    session: AsyncSession, account_id: UUID, mailbox: MailboxSignIn, sealed_password: bytes
) -> None:
    kept = {
        "address": mailbox.address,
        "host": mailbox.server.host,
        "port": mailbox.server.port,
        "sealed_password": sealed_password,
        "connected_at": func.now(),
        "sends_automatically": False,
    }
    await session.execute(
        insert(_MAILBOX)
        .values(account_id=account_id, **kept)
        .on_conflict_do_update(index_elements=[_MAILBOX.account_id], set_=kept)
    )
    await withdraw_approved_emails(session, account_id)


async def find_sealed_password(session: AsyncSession, account_id: UUID) -> bytes | None:
    return await session.scalar(
        select(_MAILBOX.sealed_password).where(_MAILBOX.account_id == account_id)
    )


async def forget_connected_mailbox(session: AsyncSession, account_id: UUID) -> None:
    await session.execute(delete(_MAILBOX).where(_MAILBOX.account_id == account_id))
    await withdraw_approved_emails(session, account_id)


async def send_automatically(session: AsyncSession, account_id: UUID, *, turned_on: bool) -> bool:
    """For the emails written from now on. Turned off, those it approved wait for the person.
    False when no mailbox is connected."""
    changed = await session.scalar(
        update(_MAILBOX)
        .where(_MAILBOX.account_id == account_id)
        .values(sends_automatically=turned_on)
        .returning(_MAILBOX.account_id)
    )
    if not turned_on:
        await withdraw_approved_emails(session, account_id, of_the_agent_only=True)
    return changed is not None
