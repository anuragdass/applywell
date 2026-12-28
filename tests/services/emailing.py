"""One person with a connected mailbox who has applied for a job, and stand-ins for the outside."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import override

import httpx2
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select, update

from applywell.clients.personal_mail import MailboxSignInError, MailOutcome, PersonalMail
from applywell.config import Settings
from applywell.db.connected_mailboxes import (
    forget_connected_mailbox,
    keep_connected_mailbox,
    send_automatically,
)
from applywell.db.connection import Database
from applywell.db.email_sending import claim_email_to_send, emails_to_send
from applywell.db.models import ConnectedMailboxRecord, JobPostingRecord, RecruiterEmailRecord
from applywell.db.recruiter_emails import (
    claim_email_to_prepare,
    emails_to_prepare,
    plan_recruiter_emails,
)
from applywell.schemas.applications import WantedJob
from applywell.schemas.connected_mailbox import GMAIL, MailboxSignIn, SignInProblem
from applywell.schemas.mail import OutgoingMessage
from applywell.schemas.profile import FullName
from applywell.schemas.recruiter_contact import RecruiterContact
from applywell.schemas.recruiter_emails import EmailClaim, EmailText
from applywell.services.applications import record_applied_by_hand
from applywell.services.email_preparation import prepare_recruiter_email
from applywell.services.email_sending import EmailTools, send_recruiter_email, sending_pace
from applywell.services.profile import save_user_fact
from applywell.services.recruiter_emails import (
    EmailView,
    approve_email,
    read_email,
    write_email,
)
from applywell.services.secret_storage import SecretStorage
from tests.conftest import database_time
from tests.graphs.test_application import TODAY, ai, board_id, job
from tests.services.reading_samples import upload

__all__ = ["ai", "board_id", "job", "mailing"]

ADDRESS = "asha.rao@example.com"
APP_PASSWORD = "abcdefghijklmnop"
KEY = SecretStr("an-encryption-key-for-the-tests-of-mailboxes")
MEERA = RecruiterContact(address="meera@orchard.example", source="person")


class Postbox(PersonalMail):
    """Stands in for the mail server of the person."""

    def __init__(self) -> None:
        super().__init__(1)
        self.outcome: MailOutcome = "sent"
        self.problem: SignInProblem | None = None
        self.before_it_begins: Callable[[], Awaitable[object]] | None = None
        self.while_it_leaves: Callable[[], Awaitable[object]] | None = None
        self.signed_in: list[MailboxSignIn] = []
        self.taken: list[OutgoingMessage] = []
        self.senders: list[str] = []

    @override
    async def send(
        self,
        mailbox: MailboxSignIn,
        sender_name: str,
        message: OutgoingMessage,
        begin: Callable[[], Awaitable[bool]],
        *,
        timeout_seconds: float,
    ) -> MailOutcome:
        self.signed_in.append(mailbox)
        if self.problem:
            raise MailboxSignInError(self.problem)
        if self.before_it_begins:
            await self.before_it_begins()
        if not await begin():
            return "not_begun"
        self.senders.append(sender_name)
        self.taken.append(message)
        if self.while_it_leaves:
            await self.while_it_leaves()
        return self.outcome


def _nobody_known(_: httpx2.Request) -> httpx2.Response:
    raise AssertionError("the lookup service must not be asked")


@dataclass
class Mailing:
    database: Database
    settings: Settings
    job: WantedJob
    postbox: Postbox = field(default_factory=Postbox)
    lookup: Callable[[httpx2.Request], httpx2.Response] = _nobody_known

    @property
    def tools(self) -> EmailTools:
        secrets = SecretStorage(self.settings.encryption_keys)
        return EmailTools(self.database, self.postbox, secrets, self.settings)

    async def connect(self, address: str = ADDRESS) -> None:
        password = SecretStr(APP_PASSWORD)
        sealed = self.tools.secrets.seal(password, "mailbox", self.job.account_id)
        mailbox = MailboxSignIn(address=address, server=GMAIL, app_password=password)
        async with self.database.unit_of_work() as session:
            await keep_connected_mailbox(session, self.job.account_id, mailbox, sealed)

    async def disconnect(self) -> None:
        async with self.database.unit_of_work() as session:
            await forget_connected_mailbox(session, self.job.account_id)

    async def send_automatically(self, *, turned_on: bool = True) -> None:
        async with self.database.unit_of_work() as session:
            assert await send_automatically(session, self.job.account_id, turned_on=turned_on)

    async def apply_to(self, job: WantedJob) -> None:
        assert await record_applied_by_hand(job, database=self.database)

    async def post_says(self, words: str) -> None:
        async with self.database.unit_of_work() as session:
            await session.execute(update(JobPostingRecord).values(description=words))

    async def plan(self) -> list[WantedJob]:
        async with self.database.unit_of_work() as session:
            await plan_recruiter_emails(session)
        return await self.to_prepare()

    async def to_prepare(self) -> list[WantedJob]:
        async with self.database.unit_of_work() as session:
            return list(await emails_to_prepare(session, 10))

    async def ask(
        self, job: WantedJob | None = None, contact: RecruiterContact | None = MEERA
    ) -> bool:
        return await write_email(job or self.job, contact=contact, database=self.database)

    async def try_claim_to_prepare(self, job: WantedJob | None = None) -> EmailClaim | None:
        async with self.database.unit_of_work() as session:
            return await claim_email_to_prepare(session, job or self.job, 60)

    async def claim_to_prepare(self, job: WantedJob | None = None) -> EmailClaim:
        claim = await self.try_claim_to_prepare(job)
        assert claim is not None
        return claim

    async def prepare(self, claim: EmailClaim) -> None:
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(self.lookup)) as http:
            await prepare_recruiter_email(
                claim, today=TODAY, database=self.database, http=http, settings=self.settings
            )

    async def write(
        self, job: WantedJob | None = None, contact: RecruiterContact | None = MEERA
    ) -> None:
        assert await self.ask(job, contact)
        await self.prepare(await self.claim_to_prepare(job))

    async def view(self, job: WantedJob | None = None) -> EmailView:
        return await read_email(job or self.job, database=self.database)

    async def approve(self, job: WantedJob | None = None, text: EmailText | None = None) -> bool:
        """As the page shows it, with other words when there are some."""
        content = (await self.view(job)).content
        assert content is not None
        return await approve_email(
            job or self.job, seen=content.key, text=text or content.text, database=self.database
        )

    async def to_send(self) -> list[WantedJob]:
        async with self.database.unit_of_work() as session:
            pace = sending_pace(self.settings)
            return list(await emails_to_send(session, limit=10, pace=pace))

    async def try_claim_to_send(self, job: WantedJob | None = None) -> EmailClaim | None:
        async with self.database.unit_of_work() as session:
            return await claim_email_to_send(
                session, job or self.job, lease_seconds=60, pace=sending_pace(self.settings)
            )

    async def claim_to_send(self, job: WantedJob | None = None) -> EmailClaim:
        claim = await self.try_claim_to_send(job)
        assert claim is not None
        return claim

    async def send(self, job: WantedJob | None = None) -> None:
        await send_recruiter_email(await self.claim_to_send(job), self.tools)

    async def record(self, job: WantedJob | None = None) -> RecruiterEmailRecord:
        about = job or self.job
        async with self.database.unit_of_work() as session:
            query = select(RecruiterEmailRecord).where(
                RecruiterEmailRecord.account_id == about.account_id,
                RecruiterEmailRecord.posting_id == about.posting_id,
            )
            return (await session.scalars(query)).one()

    async def state(self, job: WantedJob | None = None) -> tuple[str, str | None]:
        record = await self.record(job)
        return record.state, record.problem

    async def end_wait(self) -> None:
        async with self.database.unit_of_work() as session:
            await session.execute(
                update(RecruiterEmailRecord)
                .where(RecruiterEmailRecord.next_step_at.is_not(None))
                .values(next_step_at=func.now(), leased_until=None)
            )

    async def let_pass(self, time: timedelta) -> None:
        """Since the last emails began to leave and the mailbox was connected."""
        async with self.database.unit_of_work() as session:
            await session.execute(
                update(RecruiterEmailRecord).values(begun_at=RecruiterEmailRecord.begun_at - time)
            )
            await session.execute(
                update(ConnectedMailboxRecord).values(
                    connected_at=ConnectedMailboxRecord.connected_at - time
                )
            )

    async def seconds_to_wait(self) -> float:
        next_step_at = (await self.record()).next_step_at
        assert next_step_at is not None
        return (next_step_at - await database_time(self.database)).total_seconds()


@pytest.fixture
async def mailing(database: Database, ai: Settings, job: WantedJob) -> Mailing:
    settings = ai.model_copy(update={"encryption_keys": (KEY,)})
    mailing = Mailing(database, settings, job)
    await save_user_fact(job.account_id, FullName(name="Asha Rao"), database=database)
    await upload(database, job.account_id)
    await mailing.connect()
    await mailing.apply_to(job)
    return mailing
