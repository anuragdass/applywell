from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

import httpx2
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select, update

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.models import JobPostingRecord, PushSubscriptionRecord, WaitingAlertRecord
from applywell.db.submissions import end_interrupted_sendings
from applywell.db.waiting_alerts import due_alerts
from applywell.schemas.application_forms import Question
from applywell.schemas.applications import WantedApplication, WantedJob
from applywell.schemas.profile import FullName
from applywell.schemas.push import PushMessage, new_vapid_private_key
from applywell.schemas.recruiter_emails import EmailState, ListedEmail
from applywell.services.alert_planning import plan_alert
from applywell.services.application_sending import record_failed_attempt
from applywell.services.job_decisions import decide_on_job
from applywell.services.profile import save_user_fact
from applywell.services.push_alerts import PushAlerts
from applywell.services.waiting_alerts import send_waiting_alert, waiting_alert
from tests.conftest import add_account, database_time
from tests.db.test_autopilot import (
    change_the_name,
    during_the_next_preparation,
    prepare_for_a_changed_form,
    switch_on,
)
from tests.db.test_connection import checked_out
from tests.db.test_push_subscriptions import save
from tests.db.test_resume_facts import upload
from tests.db.test_submissions import approve_as_shown, begin, claim
from tests.graphs.test_application import EMAIL, ai, ask_in_form, board_id, job, prepare, state
from tests.push_service import Browser, PushService
from tests.services.application_answers.asking import asked
from tests.services.test_applications import answer, other_job

__all__ = ["ai", "board_id", "job", "other_job"]

PRONOUNS = asked("Pronouns", field="question_pronouns")
PAY = asked("Expected salary", field="question_pay")


@dataclass(frozen=True)
class Alerting:
    database: Database
    settings: Settings
    alerts: PushAlerts
    service: PushService
    job: WantedJob

    async def turn_on(self, account_id: UUID, name: str) -> Browser:
        browser = Browser(endpoint=f"https://fcm.googleapis.com/fcm/send/{name}")
        await self.save(account_id, browser)
        return browser

    async def save(self, account_id: UUID, browser: Browser) -> UUID:
        keys = await self.alerts.keys()
        assert keys
        return await save(self.database, account_id, browser, uuid4(), server_key=keys.server_key)

    async def ask(self, job: WantedJob, *questions: Question) -> None:
        await ask_in_form(self.database, job.posting_id, *questions)
        await decide_on_job(job.account_id, job.posting_id, "undo", database=self.database)
        await decide_on_job(job.account_id, job.posting_id, "apply", database=self.database)
        await self.prepare(job)

    async def prepare(self, job: WantedJob) -> None:
        await prepare(self.database, self.settings, job)

    async def change_the_profile(self, name: str) -> None:
        await save_user_fact(self.job.account_id, FullName(name=name), database=self.database)
        await self.prepare(self.job)

    async def waiting(self) -> list[WaitingAlertRecord]:
        async with self.database.unit_of_work() as session:
            return list(await session.scalars(select(WaitingAlertRecord)))

    async def seconds_to_wait(self) -> int:
        [alert] = await self.waiting()
        return round((alert.due_at - await database_time(self.database)).total_seconds())

    async def send_due(self) -> None:
        async with self.database.unit_of_work() as session:
            due = await due_alerts(session, 10)
        for subscription_id in due:
            await send_waiting_alert(
                subscription_id,
                alerts=self.alerts,
                database=self.database,
                settings=self.settings,
            )

    async def after_the_wait(self) -> None:
        async with self.database.unit_of_work() as session:
            await session.execute(
                update(WaitingAlertRecord).values(due_at=func.now(), leased_until=None)
            )
        await self.send_due()

    async def browsers(self) -> int:
        async with self.database.unit_of_work() as session:
            return len((await session.scalars(select(PushSubscriptionRecord.id))).all())


@pytest.fixture
def world(database: Database, ai: Settings, job: WantedJob) -> Alerting:
    keys = {
        "vapid_private_key": SecretStr(new_vapid_private_key()),
        "vapid_contact_email": "owner@example.com",
    }
    settings, service = ai.model_copy(update=keys), PushService()
    return Alerting(database, settings, PushAlerts(database, service, settings), service, job)


@pytest.fixture
async def browser(world: Alerting) -> Browser:
    return await world.turn_on(world.job.account_id, "first")


def read(browser: Browser, requests: Sequence[httpx2.Request]) -> list[PushMessage]:
    return [browser.read(request) for request in requests]


async def test_an_application_with_a_question_leads_to_one_alert_after_a_while(
    world: Alerting,
) -> None:
    browser = await world.turn_on(world.job.account_id, "first")
    await world.ask(world.job, PRONOUNS)

    await world.send_due()
    assert world.service.received == []
    assert 115 <= await world.seconds_to_wait() <= 120
    await world.after_the_wait()

    [message] = read(browser, world.service.received)
    assert message.title == "An application needs your answers"
    assert message.path == f"/applications/{world.job.posting_id}"
    assert "Gardener" not in message.model_dump_json()
    assert world.service.received[0].headers["ttl"] == "86400"
    assert await world.waiting() == []


async def test_an_application_that_is_ready_asks_for_the_approval(
    world: Alerting, browser: Browser
) -> None:
    await world.ask(world.job, EMAIL)

    await world.after_the_wait()

    [message] = read(browser, world.service.received)
    assert message.title == "An application waits for your approval"
    assert message.path == f"/applications/{world.job.posting_id}"


async def test_a_profile_that_changes_meanwhile_delays_the_alert_but_does_not_lose_it(
    world: Alerting, browser: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    during_the_next_preparation(monkeypatch, lambda: change_the_name(world.database, world.job))
    await world.ask(world.job, EMAIL)
    await world.after_the_wait()
    assert world.service.received == []
    await world.prepare(world.job)
    await world.after_the_wait()

    [message] = read(browser, world.service.received)
    assert message.title == "An application waits for your approval"


async def test_a_preparation_that_was_overtaken_plans_no_alert(
    world: Alerting, browser: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    during_the_next_preparation(
        monkeypatch, lambda: prepare_for_a_changed_form(world.database, world.job)
    )
    await world.ask(world.job, EMAIL)
    planned_too_early = await world.waiting()
    await world.prepare(world.job)

    assert planned_too_early == []
    assert len(await world.waiting()) == 1


async def test_an_alert_waits_while_its_application_is_prepared_again(
    world: Alerting, browser: Browser
) -> None:
    await world.ask(world.job, PRONOUNS)
    await prepare_for_a_changed_form(world.database, world.job)
    for _ in range(world.settings.alert_max_attempts + 1):
        await world.after_the_wait()
    [alert] = await world.waiting()
    received, waits = len(world.service.received), await world.seconds_to_wait()
    await world.prepare(world.job)
    await world.after_the_wait()

    assert (received, alert.unfinished_claims, alert.leased_until) == (0, 0, None)
    assert 115 <= waits <= 120
    [message] = read(browser, world.service.received)
    assert message.title == "An application needs your answers"
    assert await world.waiting() == []


@pytest.fixture
async def told(world: Alerting, browser: Browser) -> WantedJob:
    await world.ask(world.job, PRONOUNS)
    await world.after_the_wait()
    assert len(world.service.received) == 1
    return world.job


@pytest.mark.usefixtures("told")
async def test_a_new_one_that_is_prepared_again_is_told_and_no_older_one_in_its_place(
    world: Alerting, browser: Browser, other_job: WantedJob
) -> None:
    await world.ask(other_job, PAY)
    await prepare_for_a_changed_form(world.database, other_job)
    await world.after_the_wait()
    received, waits = len(world.service.received), await world.seconds_to_wait()
    await world.prepare(other_job)
    await world.after_the_wait()

    assert received == 1
    assert 115 <= waits <= 120
    [_, message] = read(browser, world.service.received)
    assert message.title == "An application needs your answers"
    assert message.path == f"/applications/{other_job.posting_id}"
    assert await world.waiting() == []


@pytest.mark.usefixtures("told")
async def test_a_less_pressing_new_one_is_told_rather_than_an_older_one(
    world: Alerting, browser: Browser, other_job: WantedJob
) -> None:
    await world.ask(other_job, EMAIL)
    await world.after_the_wait()

    [_, message] = read(browser, world.service.received)
    assert message.title == "An application waits for your approval"
    assert message.path == f"/applications/{other_job.posting_id}"


@pytest.mark.usefixtures("told")
async def test_an_older_one_is_not_told_again_when_the_new_one_is_gone(
    world: Alerting, other_job: WantedJob
) -> None:
    await world.ask(other_job, PAY)
    await decide_on_job(other_job.account_id, other_job.posting_id, "skip", database=world.database)
    await world.after_the_wait()

    assert len(world.service.received) == 1
    assert await world.waiting() == []


@pytest.mark.usefixtures("told")
@pytest.mark.parametrize(
    ("is_interrupted", "title"),
    [
        (False, "An application could not be sent"),
        (True, "An application may not have arrived"),
    ],
)
async def test_what_became_of_a_sending_is_told_rather_than_an_older_question(
    world: Alerting, browser: Browser, other_job: WantedJob, *, is_interrupted: bool, title: str
) -> None:
    await world.ask(other_job, EMAIL)
    await world.after_the_wait()
    assert await approve_as_shown(world.database, other_job)
    claimed = await claim(world.database, other_job)
    if is_interrupted:
        assert await begin(world.database, claimed)
        async with world.database.unit_of_work() as session:
            [account_id] = await end_interrupted_sendings(session, 0)
            await plan_alert(session, account_id, world.settings)
    else:
        only_one = world.settings.model_copy(update={"submission_max_attempts": 1})
        await record_failed_attempt(claimed, database=world.database, settings=only_one)
    await world.after_the_wait()

    last = read(browser, world.service.received)[-1]
    assert (last.title, last.path) == (title, f"/applications/{other_job.posting_id}")


async def test_what_an_alert_leaves_out_is_told_with_the_next(
    world: Alerting, browser: Browser, other_job: WantedJob
) -> None:
    await world.ask(other_job, EMAIL)
    await world.ask(world.job, PRONOUNS)
    for _ in range(2):
        await world.after_the_wait()

    first, second = read(browser, world.service.received)
    assert first.path == f"/applications/{world.job.posting_id}"
    assert second.title == "An application waits for your approval"
    assert second.path == f"/applications/{other_job.posting_id}"
    assert await world.waiting() == []


@pytest.mark.parametrize("is_first", [True, False])
async def test_a_new_one_does_not_wait_for_another_that_is_told_once_it_is_prepared(
    world: Alerting, browser: Browser, other_job: WantedJob, *, is_first: bool
) -> None:
    asked_in_turn = [world.job, other_job] if is_first else [other_job, world.job]
    for one in asked_in_turn:
        await world.ask(one, PRONOUNS)
    await prepare_for_a_changed_form(world.database, other_job)
    await world.after_the_wait()
    waits = await world.seconds_to_wait()
    await world.after_the_wait()
    [first] = read(browser, world.service.received)
    await world.prepare(other_job)
    await world.after_the_wait()

    assert first.path == f"/applications/{world.job.posting_id}"
    assert 3590 <= waits <= 3600
    [_, second] = read(browser, world.service.received)
    assert second.title == "An application needs your answers"
    assert second.path == f"/applications/{other_job.posting_id}"
    assert await world.waiting() == []


async def test_what_autopilot_leaves_to_the_person_after_two_changes_is_told(
    world: Alerting, browser: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    await switch_on(world.database, world.job.account_id)
    question = asked("What drives you?", field="question_drive")
    await ask_in_form(world.database, world.job.posting_id, question)

    async def prepare_by_code() -> None:
        await prepare(world.database, world.settings, world.job, with_model=False)

    await prepare_by_code()
    await answer(world.database, world.job, question_drive="Growing things")
    await world.after_the_wait()
    assert world.service.received == []
    await prepare_for_a_changed_form(world.database, world.job)
    during_the_next_preparation(monkeypatch, lambda: change_the_name(world.database, world.job))
    await prepare_by_code()
    assert await world.waiting() == []
    await prepare_by_code()
    await world.after_the_wait()

    [message] = read(browser, world.service.received)
    assert message.title == "An application waits for your approval"


async def test_an_open_question_is_told_once_although_an_answer_needs_a_look(
    world: Alerting, browser: Browser
) -> None:
    await switch_on(world.database, world.job.account_id)
    question = asked("What drives you?", field="question_drive")
    await ask_in_form(world.database, world.job.posting_id, question, PRONOUNS)
    await prepare(world.database, world.settings, world.job, with_model=False)
    await answer(world.database, world.job, question_drive="Growing things")
    await world.after_the_wait()
    await change_the_name(world.database, world.job)
    await prepare(world.database, world.settings, world.job, with_model=False)

    assert len(world.service.received) == 1
    assert await world.waiting() == []


async def test_a_changed_profile_asks_again_only_for_what_was_approved(
    world: Alerting, browser: Browser
) -> None:
    await world.ask(world.job, EMAIL)
    await world.after_the_wait()
    await world.change_the_profile("Robin Example")
    assert await world.waiting() == []

    assert await approve_as_shown(world.database, world.job)
    await world.change_the_profile("Robin Sample")
    await world.after_the_wait()

    assert len(read(browser, world.service.received)) == 2


async def test_several_applications_make_one_alert_in_every_browser_of_the_person(
    world: Alerting,
    browser: Browser,
    other_job: WantedJob,
) -> None:
    second = await world.turn_on(world.job.account_id, "second")
    stranger = await add_account(world.database, "other@example.com")
    await world.turn_on(stranger, "stranger")
    await world.ask(world.job, PRONOUNS)
    await world.ask(other_job, PRONOUNS)

    await world.after_the_wait()

    by_address = {str(request.url): request for request in world.service.received}
    assert len(world.service.received) == 2
    for told in (browser, second):
        message = told.read(by_address[told.endpoint])
        assert message.title == "2 applications need your answers"
        assert message.path == "/applications"


@pytest.mark.usefixtures("browser")
@pytest.mark.parametrize("ending", ["approved", "undone", "closed"])
async def test_an_alert_is_dropped_when_nothing_waits_any_more(
    world: Alerting,
    ending: str,
) -> None:
    await world.ask(world.job, PRONOUNS)
    match ending:
        case "approved":
            await answer(world.database, world.job, question_pronouns="they/them")
            assert await approve_as_shown(world.database, world.job)
        case "undone":
            await decide_on_job(
                world.job.account_id, world.job.posting_id, "undo", database=world.database
            )
        case _:
            async with world.database.unit_of_work() as session:
                await session.execute(update(JobPostingRecord).values(closed_at=func.now()))

    await world.after_the_wait()

    assert world.service.received == []
    assert await world.waiting() == []


@pytest.mark.usefixtures("browser")
async def test_the_same_question_is_told_once_and_a_new_one_after_the_spacing(
    world: Alerting,
    other_job: WantedJob,
) -> None:
    await world.ask(world.job, PRONOUNS)
    await world.after_the_wait()
    await answer(world.database, world.job, keep=True, question_pronouns="they/them")
    await answer(world.database, world.job, question_pronouns=None)
    await state(FullName(name="Robin Example"), world.database, world.job)
    await world.prepare(world.job)
    assert await world.waiting() == []

    await world.ask(other_job, PAY)

    assert 3590 <= await world.seconds_to_wait() <= 3600
    assert len(world.service.received) == 1


@pytest.mark.usefixtures("browser")
async def test_an_open_question_that_stays_open_is_not_told_again(
    world: Alerting,
) -> None:
    await world.ask(world.job, PRONOUNS, PAY)
    await world.after_the_wait()
    await answer(world.database, world.job, keep=True, question_pronouns="they/them")
    await upload(world.database, world.job.account_id)
    await world.prepare(world.job)

    assert await world.waiting() == []


@pytest.mark.usefixtures("browser")
async def test_a_question_that_comes_up_while_an_alert_is_sent_gets_its_own(
    world: Alerting,
    other_job: WantedJob,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await world.ask(world.job, PRONOUNS)
    send = world.service.handle_async_request

    async def asked_meanwhile(request: httpx2.Request) -> httpx2.Response:
        assert checked_out(world.database) == 0
        await world.ask(other_job, PRONOUNS)
        return await send(request)

    monkeypatch.setattr(world.service, "handle_async_request", asked_meanwhile)
    await world.after_the_wait()

    [alert] = await world.waiting()
    assert (alert.leased_until, alert.unfinished_claims) == (None, 0)
    assert 3590 <= await world.seconds_to_wait() <= 3600


@pytest.mark.usefixtures("browser")
async def test_a_service_that_is_down_is_tried_again_with_growing_waits_and_then_given_up(
    world: Alerting,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await world.ask(world.job, PRONOUNS)
    world.service.status = 503
    waits = []
    for _ in range(world.settings.alert_max_attempts - 1):
        await world.after_the_wait()
        waits.append(await world.seconds_to_wait())
    await world.after_the_wait()

    assert waits == pytest.approx([60, 120, 240, 480], abs=2)
    assert await world.waiting() == []
    assert "An alert was not sent: the push service answered with status 503" in caplog.text
    assert "fcm.googleapis.com" not in caplog.text


@pytest.mark.usefixtures("browser")
async def test_the_wait_a_service_asks_for_is_kept(
    world: Alerting,
) -> None:
    await world.ask(world.job, PRONOUNS)
    world.service.status, world.service.headers = 429, {"Retry-After": "900"}

    await world.after_the_wait()

    assert 890 <= await world.seconds_to_wait() <= 900


@pytest.mark.usefixtures("browser")
@pytest.mark.parametrize(("status", "browsers_left"), [(410, 0), (403, 1)])
async def test_a_browser_that_is_gone_is_forgotten_and_a_refusal_is_final(
    world: Alerting,
    status: int,
    browsers_left: int,
) -> None:
    async with world.database.unit_of_work() as session:
        await session.execute(
            update(PushSubscriptionRecord).values(created_at=func.now() - timedelta(minutes=1))
        )
    await world.ask(world.job, PRONOUNS)
    world.service.status = status

    await world.after_the_wait()

    assert await world.browsers() == browsers_left
    assert await world.waiting() == []


@pytest.mark.usefixtures("browser")
async def test_a_sending_that_dies_is_repeated_after_its_lease_but_not_for_ever(
    world: Alerting,
) -> None:
    await world.ask(world.job, PRONOUNS)
    world.service.failure = lambda: RuntimeError("the process died")
    for _ in range(world.settings.alert_max_attempts):
        with pytest.raises(RuntimeError):
            await world.after_the_wait()
        await world.send_due()
    tries = len(world.service.received)

    await world.after_the_wait()

    assert tries == len(world.service.received) == world.settings.alert_max_attempts
    assert await world.waiting() == []


async def test_a_browser_set_up_with_other_keys_gets_nothing_and_stays_known(
    world: Alerting,
) -> None:
    await save(world.database, world.job.account_id, Browser(), server_key="another")
    await world.ask(world.job, PRONOUNS)

    await world.after_the_wait()

    assert await world.browsers() == 1
    assert world.service.received == []
    assert await world.waiting() == []


async def test_turning_alerts_on_again_keeps_what_waits(
    world: Alerting,
    browser: Browser,
) -> None:
    await world.ask(world.job, PRONOUNS)

    known_as = await world.save(world.job.account_id, browser)

    [alert] = await world.waiting()
    assert alert.subscription_id == known_as


BASE = WantedApplication(
    posting_id=uuid4(),
    title="Gardener",
    company="Example Orchard",
    places=(),
    url="https://example.com/job",
    still_open=True,
    state="ready",
    open_questions=0,
)
QUESTIONS = BASE.model_copy(update={"state": "needs_you"})
STOPPED = BASE.model_copy(update={"submission": "stopped"})
UNCONFIRMED = BASE.model_copy(update={"submission": "unconfirmed", "still_open": False})
OUTDATED = BASE.model_copy(update={"is_outdated": True})
APPROVED = BASE.model_copy(update={"submission": "approved"})
SENT = BASE.model_copy(update={"submission": "sent"})


@pytest.mark.parametrize(
    ("applications", "title"),
    [
        ([BASE, UNCONFIRMED, STOPPED, QUESTIONS], "An application needs your answers"),
        ([BASE, UNCONFIRMED, STOPPED, STOPPED], "2 applications could not be sent"),
        ([BASE, UNCONFIRMED, SENT], "An application may not have arrived"),
        ([BASE] * 12, "12 applications wait for your approval"),
        ([OUTDATED], "An application waits for your approval"),
    ],
)
def test_the_most_pressing_thing_is_told(applications: list[WantedApplication], title: str) -> None:
    message = waiting_alert(applications)

    assert message is not None
    assert message.title == title


def email(state: EmailState) -> ListedEmail:
    return ListedEmail(
        posting_id=uuid4(),
        title="Gardener",
        company="Example Orchard",
        state=state,
        address="meera@orchard.example",
        ended_at=None,
    )


def test_what_goes_on_by_itself_is_not_told() -> None:
    going_on: tuple[EmailState, ...] = ("preparing", "approved", "sending", "sent", "not_wanted")

    assert waiting_alert([APPROVED, SENT], [email(state) for state in going_on]) is None


def test_emails_are_told_after_the_applications() -> None:
    waiting = [email("to_check"), email("not_sent"), email("unconfirmed")]

    first = waiting_alert([BASE], waiting)
    one = waiting_alert([], waiting[:1])
    many = waiting_alert([], waiting)

    assert first
    assert first.title == "An application waits for your approval"
    assert one
    assert (one.title, one.path) == (
        "An email to a recruiter waits for you",
        f"/applications/{waiting[0].posting_id}/email",
    )
    assert many
    assert (many.title, many.path) == (
        "3 emails to recruiters wait for you",
        "/applications/emails",
    )


async def test_what_autopilot_approves_needs_no_alert(world: Alerting) -> None:
    await world.turn_on(world.job.account_id, "one")
    await switch_on(world.database, world.job.account_id)
    await world.ask(world.job, EMAIL)
    approved = await world.waiting()

    await world.ask(world.job, EMAIL, PRONOUNS)

    assert approved == []
    assert len(await world.waiting()) == 1
