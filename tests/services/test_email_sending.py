import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from functools import partial
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from applywell.clients.personal_mail import MailOutcome
from applywell.db.agent_state import set_paused
from applywell.db.email_sending import begin_email, end_interrupted_emails
from applywell.db.models import EventRecord, WaitingAlertRecord
from applywell.schemas.applications import WantedJob
from applywell.schemas.connected_mailbox import SignInProblem
from applywell.schemas.profile import FullName
from applywell.schemas.recruiter_emails import EmailText
from applywell.services.applications import forget_applied_by_hand
from applywell.services.email_sending import give_up_sending, record_failed_sending, sending_pace
from applywell.services.profile import save_user_fact
from applywell.services.recruiter_emails import (
    approve_email,
    decline_email,
    settle_email,
    take_back_email,
)
from tests.db.test_push_subscriptions import save
from tests.push_service import Browser as AlertedBrowser
from tests.services.emailing import (
    ADDRESS,
    APP_PASSWORD,
    MEERA,
    Mailing,
    ai,
    board_id,
    job,
    mailing,
)
from tests.services.reading_samples import FILES
from tests.services.test_applications import other_job

__all__ = ["ai", "board_id", "job", "mailing", "other_job"]

OTHER_WORDS = EmailText(subject="Gardener", body="Hello Meera,\n\nI am Asha.")


@pytest.fixture
async def approved(mailing: Mailing) -> Mailing:
    await mailing.write()
    assert await mailing.approve()
    return mailing


async def pause(mailing: Mailing, *, paused: bool = True) -> None:
    async with mailing.database.unit_of_work() as session:
        await set_paused(session, mailing.job.account_id, paused)


async def both_approved(mailing: Mailing, other_job: WantedJob) -> None:
    await mailing.apply_to(other_job)
    for one in (mailing.job, other_job):
        await mailing.write(one)
        assert await mailing.approve(one)


async def test_an_approved_email_goes_out_as_the_person_left_it(mailing: Mailing) -> None:
    await mailing.write()
    assert await mailing.approve(text=OTHER_WORDS)
    assert await mailing.to_send() == [mailing.job]

    await mailing.send()

    [mailbox] = mailing.postbox.signed_in
    assert (mailbox.address, mailbox.app_password.get_secret_value()) == (ADDRESS, APP_PASSWORD)
    assert mailing.postbox.senders == ["Asha Rao"]
    [message] = mailing.postbox.taken
    assert (message.recipient, message.subject) == (MEERA.address, "Gardener")
    assert message.text == (
        "Hello Meera,\n\nI am Asha.\n\n"
        "If you would rather not hear from me again, a short reply is enough."
    )
    assert message.attachment
    assert message.attachment.content == FILES["pdf"]
    assert message.attachment.media_type == "application/pdf"
    assert await mailing.state() == ("sent", None)
    assert await mailing.to_send() == []


async def test_nothing_goes_out_without_an_approval(mailing: Mailing) -> None:
    await mailing.write()

    assert await mailing.to_send() == []
    assert await mailing.try_claim_to_send() is None


async def test_an_email_that_was_sent_is_never_written_or_sent_again(approved: Mailing) -> None:
    await approved.send()

    assert not await approved.ask()
    assert not await approved.approve()
    assert not await take_back_email(approved.job, database=approved.database)
    assert not await decline_email(approved.job, database=approved.database)
    assert await approved.plan() == []
    assert await approved.state() == ("sent", None)


async def test_only_one_of_many_at_once_sends_it(approved: Mailing) -> None:
    claims = await asyncio.gather(*(approved.try_claim_to_send() for _ in range(5)))

    assert len([one for one in claims if one]) == 1


async def test_what_was_begun_cannot_begin_again(approved: Mailing) -> None:
    claim = await approved.claim_to_send()
    key = (await approved.record()).approved_key
    assert key
    pace = sending_pace(approved.settings)
    begun = []
    for _ in range(2):
        async with approved.database.unit_of_work() as session:
            begun.append(await begin_email(session, claim, key, pace=pace))

    assert begun == [True, False]


async def test_a_change_of_what_was_approved_asks_the_person_again(approved: Mailing) -> None:
    await save_user_fact(
        approved.job.account_id, FullName(name="Asha R. Rao"), database=approved.database
    )

    await approved.send()

    assert approved.postbox.signed_in == []
    assert await approved.state() == ("to_check", None)


async def test_what_the_person_did_not_see_is_not_approved(mailing: Mailing) -> None:
    await mailing.write()
    seen = await mailing.view()
    await save_user_fact(
        mailing.job.account_id, FullName(name="Asha R. Rao"), database=mailing.database
    )

    assert seen.content
    assert not await approve_email(
        mailing.job, seen=seen.content.key, text=seen.content.text, database=mailing.database
    )


@pytest.mark.parametrize("problem", ["refused", "not_secure", "not_possible", "private_server"])
async def test_a_mailbox_that_lets_nobody_in_is_tried_once_for_all(
    mailing: Mailing, other_job: WantedJob, problem: SignInProblem
) -> None:
    await both_approved(mailing, other_job)
    mailing.postbox.problem = problem

    await mailing.send()

    for one in (mailing.job, other_job):
        assert await mailing.state(one) == ("not_sent", "mailbox")
    assert len(mailing.postbox.signed_in) == 1


async def test_a_password_that_cannot_be_read_any_more_stops_them_all(approved: Mailing) -> None:
    approved.settings = approved.settings.model_copy(
        update={"encryption_keys": (SecretStr("another-encryption-key-that-came-later"),)}
    )

    await approved.send()

    assert await approved.state() == ("not_sent", "mailbox")


async def test_a_mail_server_that_does_not_answer_is_tried_for_hours(approved: Mailing) -> None:
    approved.postbox.problem = "no_answer"
    waits = []
    for _ in range(approved.settings.recruiter_email_max_attempts - 1):
        await approved.send()
        waits.append(await approved.seconds_to_wait())
        await approved.end_wait()
    await approved.send()

    assert waits == pytest.approx([300, 600, 1200, 2400, 4800], abs=5)
    assert await approved.state() == ("not_sent", "no_answer")
    assert await approved.approve()


@pytest.mark.parametrize(
    ("outcome", "state"),
    [
        ("address_refused", ("not_sent", "address_refused")),
        ("refused", ("not_sent", "refused")),
        ("unconfirmed", ("unconfirmed", None)),
    ],
)
async def test_what_the_mail_server_said_is_recorded(
    approved: Mailing, outcome: MailOutcome, state: tuple[str, str | None]
) -> None:
    approved.postbox.outcome = outcome

    await approved.send()

    assert await approved.state() == state
    assert await approved.to_send() == []


async def test_an_email_refused_for_the_moment_is_sent_later(approved: Mailing) -> None:
    approved.postbox.outcome = "later"
    await approved.send()
    record = await approved.record()
    assert (record.state, record.unfinished_claims) == ("approved", 1)
    assert await approved.seconds_to_wait() == pytest.approx(300, abs=5)

    approved.postbox.outcome = "sent"
    await approved.end_wait()
    await approved.let_pass(timedelta(minutes=5))
    await approved.send()

    assert await approved.state() == ("sent", None)


async def test_an_email_refused_again_and_again_is_given_back(approved: Mailing) -> None:
    approved.postbox.outcome = "later"
    for _ in range(approved.settings.recruiter_email_max_attempts):
        await approved.send()
        await approved.end_wait()
        await approved.let_pass(timedelta(minutes=5))

    assert await approved.state() == ("not_sent", "refused")


async def test_an_interrupted_sending_is_unconfirmed_and_the_person_settles_it(
    approved: Mailing,
) -> None:
    claim = await approved.claim_to_send()
    key = (await approved.record()).approved_key
    assert key
    async with approved.database.unit_of_work() as session:
        assert await begin_email(session, claim, key, pace=sending_pace(approved.settings))
    await record_failed_sending(claim, approved.tools)
    async with approved.database.unit_of_work() as session:
        assert await end_interrupted_emails(session, 60) == set()
    await approved.let_pass(timedelta(minutes=2))

    async with approved.database.unit_of_work() as session:
        assert await end_interrupted_emails(session, 60) == {approved.job.account_id}

    assert await approved.state() == ("unconfirmed", None)
    assert not await approved.ask()
    assert await settle_email(approved.job, left=False, database=approved.database)
    assert await approved.approve()


async def test_an_unconfirmed_email_can_turn_out_to_have_left(approved: Mailing) -> None:
    approved.postbox.outcome = "unconfirmed"
    await approved.send()

    assert await settle_email(approved.job, left=True, database=approved.database)
    assert await approved.state() == ("sent", None)
    assert not await settle_email(approved.job, left=False, database=approved.database)


async def test_attempts_that_ended_with_their_process_are_counted(approved: Mailing) -> None:
    for _ in range(approved.settings.recruiter_email_max_attempts):
        assert not await give_up_sending(await approved.claim_to_send(), approved.tools)
        await approved.end_wait()

    assert await give_up_sending(await approved.claim_to_send(), approved.tools)
    assert await approved.state() == ("not_sent", "no_answer")


async def test_nothing_goes_out_while_paused(approved: Mailing) -> None:
    await pause(approved)
    assert await approved.to_send() == []
    assert await approved.try_claim_to_send() is None

    await pause(approved, paused=False)
    approved.postbox.before_it_begins = lambda: pause(approved)
    await approved.send()

    assert approved.postbox.taken == []
    record = await approved.record()
    assert (record.state, record.unfinished_claims) == ("approved", 0)


async def test_an_approval_taken_back_in_the_last_moment_holds(approved: Mailing) -> None:
    approved.postbox.before_it_begins = lambda: take_back_email(
        approved.job, database=approved.database
    )

    await approved.send()

    assert approved.postbox.taken == []
    assert await approved.state() == ("to_check", None)


async def test_emails_leave_one_after_the_other(mailing: Mailing, other_job: WantedJob) -> None:
    await both_approved(mailing, other_job)
    assert len(await mailing.to_send()) == 1
    waiting = await mailing.claim_to_send(other_job)
    await mailing.send()

    async with mailing.database.unit_of_work() as session:
        key = (await mailing.record(other_job)).approved_key
        assert key
        assert not await begin_email(session, waiting, key, pace=sending_pace(mailing.settings))
    await mailing.end_wait()
    assert await mailing.to_send() == []

    await mailing.let_pass(timedelta(minutes=3))
    assert await mailing.to_send() == [other_job]


async def test_no_more_leave_in_a_day_than_allowed(mailing: Mailing, other_job: WantedJob) -> None:
    mailing.settings = mailing.settings.model_copy(update={"recruiter_emails_per_day": 1})
    await both_approved(mailing, other_job)
    await mailing.send()
    await mailing.let_pass(timedelta(hours=23))
    assert await mailing.to_send() == []

    await mailing.let_pass(timedelta(hours=1))

    assert await mailing.to_send() == [other_job]


async def test_an_application_that_was_not_sent_after_all_gets_no_email(
    approved: Mailing,
) -> None:
    assert await forget_applied_by_hand(approved.job, database=approved.database)

    assert await approved.to_send() == []


async def test_turning_automatic_sending_off_stops_what_the_agent_approved(
    mailing: Mailing, other_job: WantedJob
) -> None:
    await mailing.apply_to(other_job)
    await mailing.write()
    assert await mailing.approve()
    await mailing.send_automatically()
    await mailing.write(
        other_job, contact=MEERA.model_copy(update={"address": "jobs@orchard.example"})
    )
    assert (await mailing.record(other_job)).by_agent

    await mailing.send_automatically(turned_on=False)

    assert await mailing.state() == ("approved", None)
    assert await mailing.state(other_job) == ("to_check", None)


@pytest.mark.parametrize("change", ["another mailbox", "none"])
async def test_a_change_of_the_mailbox_withdraws_every_approval(
    approved: Mailing, change: str
) -> None:
    await approved.send_automatically()
    if change == "none":
        await approved.disconnect()
    else:
        await approved.connect("asha@example.org")

    assert await approved.state() == ("to_check", None)
    view = await approved.view()
    assert view.missing == ("mailbox" if change == "none" else None)
    assert view.mailbox is None or not view.mailbox.sends_automatically


async def test_open_pages_are_told_of_every_change(approved: Mailing) -> None:
    async def events() -> int:
        async with approved.database.unit_of_work() as session:
            kinds = await session.scalars(select(EventRecord.kind))
            return list(kinds).count("applications_changed")

    before = await events()
    await approved.send()

    assert await events() == before + 2


@pytest.mark.parametrize("change", ["switched off", "disconnected", "connected anew"])
async def test_what_the_agent_may_no_longer_send_comes_back_to_the_person(
    mailing: Mailing, change: str
) -> None:
    changes: dict[str, Callable[[], Awaitable[None]]] = {
        "switched off": partial(mailing.send_automatically, turned_on=False),
        "disconnected": mailing.disconnect,
        "connected anew": mailing.connect,
    }
    await save(mailing.database, mailing.job.account_id, AlertedBrowser(), uuid4())
    await mailing.send_automatically()
    await mailing.write()
    mailing.postbox.outcome = "later"
    mailing.postbox.while_it_leaves = changes[change]

    await mailing.send()

    record = await mailing.record()
    assert (record.state, record.approved_key, record.by_agent) == ("to_check", None, False)
    async with mailing.database.unit_of_work() as session:
        assert await session.scalar(select(WaitingAlertRecord.subscription_id))


@pytest.mark.parametrize("anew", [True, False])
async def test_the_approval_of_the_person_outlives_the_switch_but_not_the_mailbox(
    approved: Mailing, *, anew: bool
) -> None:
    await approved.send_automatically()
    approved.postbox.outcome = "later"
    approved.postbox.while_it_leaves = partial(approved.send_automatically, turned_on=False)
    await approved.send()
    assert await approved.state() == ("approved", None)

    await approved.end_wait()
    await approved.let_pass(timedelta(minutes=5))
    approved.postbox.while_it_leaves = approved.connect if anew else approved.disconnect
    await approved.send()

    assert await approved.state() == ("to_check", None)
