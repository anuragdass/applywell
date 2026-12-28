import asyncio
import os
import sys
from datetime import timedelta
from uuid import UUID

from pydantic import SecretBytes
from sqlalchemy import func, select

from applywell.config import Settings
from applywell.db.account_links import create_link
from applywell.db.account_sessions import create_session
from applywell.db.agent_state import get_agent_state
from applywell.db.autopilot import read_autopilot, turn_on
from applywell.db.connection import Database
from applywell.db.models import AccountLinkRecord, AccountSessionRecord
from applywell.schemas.account_emails import NewLink
from applywell.schemas.autopilot import AutopilotRules
from applywell.secure_restored_data import secure
from tests.conftest import add_account
from tests.db.test_submissions import Ready, approve_as_shown, ready, records, send
from tests.graphs.test_application import ai, board_id, job
from tests.services.emailing import Mailing, mailing

__all__ = ["ai", "board_id", "job", "mailing", "ready"]

HOUR = timedelta(hours=1)
TOKEN_HASH = SecretBytes(b"t" * 32)


async def run(**environment: str) -> tuple[int | None, str]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "applywell.secure_restored_data",
        env=os.environ | environment,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    async with asyncio.timeout(30):
        said, _ = await process.communicate()
    return process.returncode, said.decode()


async def test_nothing_of_a_backup_is_sent_before_a_person_looks_again(
    database: Database, settings: Settings, ready: Ready, account_id: UUID
) -> None:
    other = await add_account(database, "other@example.com")
    sent, approved = await ready("Gardener"), await ready("Florist")
    await approve_as_shown(database, sent)
    await send(database, sent)
    await approve_as_shown(database, approved)
    async with database.unit_of_work() as session:
        await turn_on(session, account_id, AutopilotRules(per_day=5, may_miss=0))

    await secure(settings)

    assert [(one.posting_id, one.state) for one in await records(database)] == [
        (sent.posting_id, "sent")
    ]
    async with database.unit_of_work() as session:
        assert (await get_agent_state(session, account_id)).paused
        assert (await get_agent_state(session, other)).paused
        autopilot = await read_autopilot(session, account_id)
    assert autopilot is not None
    assert not autopilot.turned_on


async def test_no_email_of_a_backup_goes_out_before_a_person_looks_again(
    settings: Settings, mailing: Mailing
) -> None:
    await mailing.write()
    assert await mailing.approve()
    await mailing.send_automatically()

    await secure(settings)

    assert await mailing.state() == ("to_check", None)
    mailbox = (await mailing.view()).mailbox
    assert mailbox
    assert not mailbox.sends_automatically


async def test_nobody_gets_in_by_what_had_ended_after_the_backup(
    database: Database, account_id: UUID
) -> None:
    async with database.unit_of_work() as session:
        await create_session(session, account_id, TOKEN_HASH, HOUR)
        await create_link(
            session,
            NewLink(
                account_id=account_id,
                purpose="reset_password",
                token_hash=TOKEN_HASH,
                lifetime=HOUR,
            ),
        )

    assert await run() == (0, "")

    async with database.unit_of_work() as session:
        for record in (AccountSessionRecord, AccountLinkRecord):
            assert await session.scalar(select(func.count(record.id))) == 0


async def test_a_database_that_does_not_answer_is_named() -> None:
    status, said = await run(POSTGRES_PORT="1")

    assert status == 1
    assert "The database did not answer" in said
    assert "Traceback" not in said
