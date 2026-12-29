from collections.abc import AsyncGenerator
from dataclasses import dataclass
from uuid import UUID

import pytest
from sqlalchemy import func, select, update

from applywell.clients.mail import MailClient
from applywell.config import Settings
from applywell.db.alert_mailboxes import turn_off_alert_emails, turn_on_alert_emails
from applywell.db.connection import Database
from applywell.db.models import AccountEmailRecord
from applywell.schemas.applications import WantedJob
from applywell.schemas.mail import OutgoingMessage
from applywell.services.alert_planning import plan_alert
from applywell.services.job_decisions import decide_on_job
from tests.account_mail import Mailroom, open_mailroom, words
from tests.conftest import database_time
from tests.db.test_autopilot import prepare_for_a_changed_form
from tests.graphs.test_application import ai, ask_in_form, board_id, job, prepare
from tests.services.application_answers.asking import asked
from tests.services.test_applications import other_job

__all__ = ["ai", "board_id", "job", "other_job"]

PRONOUNS = asked("Pronouns", field="question_pronouns")


@dataclass(frozen=True)
class World:
    mailroom: Mailroom
    job: WantedJob

    @property
    def database(self) -> Database:
        return self.mailroom.database

    async def ask(self) -> None:
        await ask_in_form(self.database, self.job.posting_id, PRONOUNS)
        await prepare(self.database, self.mailroom.settings, self.job)

    async def plan(self) -> None:
        async with self.database.unit_of_work() as session:
            await plan_alert(session, self.job.account_id, self.mailroom.settings)

    async def waiting(self) -> list[AccountEmailRecord]:
        async with self.database.unit_of_work() as session:
            return list(await session.scalars(select(AccountEmailRecord)))

    async def seconds_to_wait(self) -> int:
        [email] = await self.waiting()
        assert email.due_at
        return round((email.due_at - await database_time(self.database)).total_seconds())

    async def make_due(self) -> None:
        async with self.database.unit_of_work() as session:
            await session.execute(
                update(AccountEmailRecord).values(due_at=func.now(), leased_until=None)
            )


async def switch(database: Database, account_id: UUID, *, on: bool) -> None:
    async with database.unit_of_work() as session:
        await (turn_on_alert_emails if on else turn_off_alert_emails)(session, account_id)


@pytest.fixture
async def world(database: Database, ai: Settings, job: WantedJob) -> AsyncGenerator[World]:
    async with open_mailroom(database, ai.model_copy(update={"debug": False})) as mailroom:
        await switch(database, job.account_id, on=True)
        yield World(mailroom, job)


async def test_a_question_leads_to_one_email_that_gives_nothing_private_away(
    world: World,
) -> None:
    await world.ask()
    await world.plan()
    assert await world.mailroom.deliver() == []
    assert 115 <= await world.seconds_to_wait() <= 120
    await world.make_due()

    message = await world.mailroom.deliver_one()

    assert message["To"] == "person@example.com"
    assert message["Subject"] == "An application needs your answers"
    assert f"/applications/{world.job.posting_id}" in words(message)
    assert "http://localhost:8080/settings" in words(message)
    assert "Pronouns" not in words(message)
    assert "Gardener" not in words(message)
    assert await world.waiting() == []


async def test_the_next_email_keeps_its_distance(world: World) -> None:
    await world.ask()
    await world.make_due()
    await world.mailroom.deliver_one()

    await world.plan()

    assert 3590 <= await world.seconds_to_wait() <= 3600


async def test_nothing_is_sent_once_nothing_waits(world: World) -> None:
    await world.ask()
    await decide_on_job(world.job.account_id, world.job.posting_id, "undo", database=world.database)
    await world.make_due()

    assert await world.mailroom.deliver() == []
    assert await world.waiting() == []


async def test_an_email_waits_while_its_application_is_prepared_again(world: World) -> None:
    await world.ask()
    await prepare_for_a_changed_form(world.database, world.job)
    for _ in range(world.mailroom.settings.account_email_max_attempts + 1):
        await world.make_due()
        assert await world.mailroom.deliver() == []
    [email] = await world.waiting()
    waits = await world.seconds_to_wait()
    await prepare(world.database, world.mailroom.settings, world.job)
    await world.make_due()

    assert (email.attempts, email.leased_until, email.failed_at) == (0, None, None)
    assert 115 <= waits <= 120
    assert (await world.mailroom.deliver_one())["Subject"] == "An application needs your answers"


async def test_an_older_question_is_not_sent_again_in_place_of_a_new_one(
    world: World, other_job: WantedJob
) -> None:
    await world.ask()
    await world.make_due()
    await world.mailroom.deliver_one()
    await ask_in_form(world.database, other_job.posting_id, PRONOUNS)
    await prepare(world.database, world.mailroom.settings, other_job)
    await prepare_for_a_changed_form(world.database, other_job)
    await world.make_due()
    assert await world.mailroom.deliver() == []
    await prepare(world.database, world.mailroom.settings, other_job)
    await world.make_due()

    [*_, message] = await world.mailroom.deliver()

    assert message["Subject"] == "An application needs your answers"
    assert f"/applications/{other_job.posting_id}" in words(message)
    assert await world.waiting() == []


async def test_a_new_question_is_sent_while_another_is_still_looked_at_again(
    world: World, other_job: WantedJob
) -> None:
    await world.ask()
    await ask_in_form(world.database, other_job.posting_id, PRONOUNS)
    await prepare(world.database, world.mailroom.settings, other_job)
    await prepare_for_a_changed_form(world.database, other_job)
    await world.make_due()
    first = words(await world.mailroom.deliver_one())
    waits = await world.seconds_to_wait()
    await prepare(world.database, world.mailroom.settings, other_job)
    await world.make_due()
    [*_, second] = await world.mailroom.deliver()

    assert f"/applications/{world.job.posting_id}" in first
    assert 3590 <= waits <= 3600
    assert f"/applications/{other_job.posting_id}" in words(second)
    assert await world.waiting() == []


async def test_only_who_asked_for_emails_gets_them(world: World) -> None:
    await world.ask()
    await switch(world.database, world.job.account_id, on=False)
    assert await world.waiting() == []

    await world.plan()

    assert await world.waiting() == []


async def test_local_mode_sends_no_emails(database: Database, ai: Settings, job: WantedJob) -> None:
    await switch(database, job.account_id, on=True)
    async with database.unit_of_work() as session:
        await plan_alert(session, job.account_id, ai)
        assert await session.scalar(select(func.count(AccountEmailRecord.id))) == 0


async def test_a_question_that_comes_up_while_an_email_is_sent_gets_its_own(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await world.ask()
    await world.make_due()
    send = MailClient.send

    async def asked_meanwhile(mail: MailClient, message: OutgoingMessage) -> None:
        await world.plan()
        await send(mail, message)

    monkeypatch.setattr(MailClient, "send", asked_meanwhile)
    await world.mailroom.deliver_one()

    [email] = await world.waiting()
    assert (email.leased_until, email.attempts) == (None, 0)
    assert 3590 <= await world.seconds_to_wait() <= 3600


async def test_an_email_that_was_given_up_is_tried_again_for_the_next_question(
    world: World,
) -> None:
    await world.ask()
    await world.make_due()
    world.mailroom.server.replies["DATA"] = "550 no"
    assert await world.mailroom.deliver() == []
    [given_up] = await world.waiting()
    assert given_up.due_at is None

    world.mailroom.server.replies.clear()
    await world.plan()
    await world.make_due()

    assert (await world.mailroom.deliver_one())["Subject"] == "An application needs your answers"
