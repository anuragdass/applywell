import httpx2
import pytest
from pydantic import SecretStr
from sqlalchemy import delete

from applywell.clients.chat_model import AiNotConfiguredError, InvalidModelAnswerError
from applywell.clients.hunter import LookupLaterError
from applywell.db.agent_state import set_paused
from applywell.db.models import ProfileFactRecord, ResumeRecord
from applywell.schemas.applications import WantedJob
from applywell.schemas.career import Job
from applywell.schemas.recruiter_contact import RecruiterContact
from applywell.schemas.recruiter_emails import EmailClaim
from applywell.services.email_preparation import (
    EmailPreparationProblem,
    give_up_on_email,
    put_back_email_after,
    record_failed_email,
)
from applywell.services.profile import save_user_fact
from tests.services.emailing import MEERA, Mailing, ai, board_id, job, mailing
from tests.services.resume_facts.fake_model import UseModel
from tests.services.test_applications import other_job
from tests.services.test_post_contacts import sorted_as
from tests.services.test_recruiter_letter import drafted, reviewed

__all__ = ["ai", "board_id", "job", "mailing", "other_job"]

APPLY = "Send your resume to jobs@orchard.example."
LISTED = {
    "data": {
        "organization": "Example Orchard",
        "emails": [
            {
                "value": "careers@orchard.example",
                "type": "generic",
                "provenance": "found",
                "confidence": 95,
                "sources": [{"uri": "https://orchard.example/jobs", "still_on_page": True}],
            }
        ],
    }
}


class LookupService:
    def __init__(self, status: int = 200, answer: object = LISTED) -> None:
        self.status = status
        self.answer = answer
        self.asked = 0

    def __call__(self, _: httpx2.Request) -> httpx2.Response:
        self.asked += 1
        return httpx2.Response(self.status, json=self.answer)


def with_lookup(mailing: Mailing, service: LookupService) -> LookupService:
    mailing.settings = mailing.settings.model_copy(
        update={"contact_lookup_provider": "hunter", "contact_lookup_api_key": SecretStr("a-key")}
    )
    mailing.lookup = service
    return service


async def put_back(mailing: Mailing, error: EmailPreparationProblem, claim: EmailClaim) -> None:
    await put_back_email_after(error, claim, database=mailing.database, settings=mailing.settings)


async def give_up(mailing: Mailing, claim: EmailClaim) -> bool:
    return await give_up_on_email(claim, database=mailing.database, settings=mailing.settings)


async def test_an_email_is_written_for_what_reached_an_employer_since_then(
    mailing: Mailing, use_model: UseModel
) -> None:
    await mailing.post_says(APPLY)
    use_model(sorted_as((1, "applying")))

    assert await mailing.plan() == [mailing.job]
    await mailing.prepare(await mailing.claim_to_prepare())

    view = await mailing.view()
    assert view.email
    assert view.email.state == "to_check"
    assert view.email.contact == RecruiterContact(
        address="jobs@orchard.example", source="post", shown=APPLY
    )
    assert view.content
    assert view.content.text.subject == "Application for Gardener: Asha Rao"
    assert view.content.note.startswith("Your address is in the job post. ")
    assert view.content.resume_name.endswith(".pdf")
    assert await mailing.plan() == []


async def test_nothing_is_planned_from_before_the_mailbox_was_connected(mailing: Mailing) -> None:
    await mailing.connect()

    assert await mailing.plan() == []


async def test_nothing_is_planned_without_a_mailbox_or_while_paused(mailing: Mailing) -> None:
    async with mailing.database.unit_of_work() as session:
        await set_paused(session, mailing.job.account_id, True)
    assert await mailing.plan() == []

    async with mailing.database.unit_of_work() as session:
        await set_paused(session, mailing.job.account_id, False)
    await mailing.disconnect()
    assert await mailing.plan() == []


async def test_an_application_that_is_not_with_the_employer_gets_no_email(
    mailing: Mailing, other_job: WantedJob
) -> None:
    assert other_job not in await mailing.plan()
    assert not await mailing.ask(other_job)


async def test_a_post_without_an_address_leads_to_the_lookup_once_for_each_employer(
    mailing: Mailing, other_job: WantedJob, use_model: UseModel
) -> None:
    use_model()
    service = with_lookup(mailing, LookupService())
    await mailing.apply_to(other_job)
    for one in (mailing.job, other_job):
        await mailing.write(one, contact=None)

    email = (await mailing.view(other_job)).email
    assert email
    assert email.contact == RecruiterContact(
        address="careers@orchard.example", source="lookup", page="https://orchard.example/jobs"
    )
    assert service.asked == 1


async def test_that_nobody_is_known_is_remembered_too(
    mailing: Mailing, other_job: WantedJob
) -> None:
    service = with_lookup(mailing, LookupService(answer={"data": {"emails": []}}))
    await mailing.apply_to(other_job)
    for one in (mailing.job, other_job):
        await mailing.write(one, contact=None)

    assert await mailing.state(other_job) == ("no_contact", None)
    assert service.asked == 1


@pytest.mark.parametrize(
    "service",
    [LookupService(status=401), LookupService(status=429), LookupService(answer={"data": 5})],
    ids=["key", "plan", "unknown answer"],
)
async def test_a_lookup_that_is_refused_is_not_taken_for_nobody(
    mailing: Mailing, service: LookupService
) -> None:
    with_lookup(mailing, service)
    await mailing.write(contact=None)
    assert await mailing.state() == ("not_written", "lookup_failed")

    await mailing.write(contact=None)

    assert service.asked == 2


async def test_a_lookup_that_fails_is_tried_again_and_then_reported(mailing: Mailing) -> None:
    with_lookup(mailing, LookupService(status=503))
    await mailing.ask(contact=None)
    for _ in range(mailing.settings.application_max_attempts):
        claim = await mailing.claim_to_prepare()
        with pytest.raises(LookupLaterError) as raised:
            await mailing.prepare(claim)
        await put_back(mailing, raised.value, claim)
        await mailing.end_wait()

    assert await mailing.state() == ("not_written", "lookup_failed")


async def test_without_an_address_the_person_can_name_one(mailing: Mailing) -> None:
    await mailing.write(contact=None)
    assert await mailing.state() == ("no_contact", None)

    await mailing.write(contact=MEERA)

    view = await mailing.view()
    assert view.content
    assert view.content.contact == MEERA
    assert view.content.note.startswith("If you would rather not")


async def test_another_attempt_keeps_the_address_that_was_found(
    mailing: Mailing, use_model: UseModel
) -> None:
    await mailing.post_says(APPLY)
    use_model(sorted_as((1, "applying")))
    async with mailing.database.unit_of_work() as session:
        await session.execute(delete(ProfileFactRecord))
    await mailing.write(contact=None)
    assert await mailing.state() == ("not_written", "no_name")

    assert await mailing.ask(contact=None)
    await mailing.prepare(await mailing.claim_to_prepare())

    assert await mailing.state() == ("not_written", "no_name")


async def test_an_email_that_speaks_of_a_resume_needs_one(mailing: Mailing) -> None:
    async with mailing.database.unit_of_work() as session:
        await session.execute(delete(ResumeRecord))

    await mailing.write()

    assert await mailing.state() == ("not_written", "no_resume")


async def test_an_ai_that_cannot_serve_costs_no_attempt(mailing: Mailing) -> None:
    await mailing.ask()

    await put_back(mailing, AiNotConfiguredError(), await mailing.claim_to_prepare())

    record = await mailing.record()
    assert (record.state, record.leased_until, record.unfinished_claims) == ("preparing", None, 0)
    assert await mailing.seconds_to_wait() == pytest.approx(900, abs=5)


async def test_after_too_many_bad_answers_the_person_is_told(mailing: Mailing) -> None:
    await mailing.ask()
    for _ in range(mailing.settings.application_max_attempts):
        claim = await mailing.claim_to_prepare()
        await put_back(mailing, InvalidModelAnswerError("made up"), claim)
        await mailing.end_wait()

    assert await mailing.state() == ("not_written", "ai_failed")


async def test_attempts_that_ended_with_their_process_are_counted(mailing: Mailing) -> None:
    await mailing.ask()
    for _ in range(mailing.settings.application_max_attempts):
        assert not await give_up(mailing, await mailing.claim_to_prepare())
        await mailing.end_wait()

    assert await give_up(mailing, await mailing.claim_to_prepare())
    assert await mailing.state() == ("not_written", "ai_failed")


async def test_a_late_preparation_writes_nothing(mailing: Mailing) -> None:
    await mailing.ask()
    late = await mailing.claim_to_prepare()
    await mailing.end_wait()
    await mailing.claim_to_prepare()

    await mailing.prepare(late)
    await record_failed_email(late, database=mailing.database, settings=mailing.settings)

    record = await mailing.record()
    assert (record.state, record.body, record.unfinished_claims) == ("preparing", None, 2)


async def test_only_one_of_two_gets_an_email_to_write(mailing: Mailing) -> None:
    await mailing.ask()

    assert await mailing.try_claim_to_prepare()
    assert await mailing.try_claim_to_prepare() is None


async def test_the_agent_approves_only_what_it_writes_after_it_was_allowed_to(
    mailing: Mailing, other_job: WantedJob
) -> None:
    await mailing.apply_to(other_job)
    await mailing.write()
    await mailing.send_automatically()
    other = MEERA.model_copy(update={"address": "jobs@orchard.example"})
    await mailing.write(other_job, contact=other)

    assert await mailing.state() == ("to_check", None)
    record = await mailing.record(other_job)
    assert (record.state, record.by_agent) == ("approved", True)


@pytest.fixture
async def planted(mailing: Mailing) -> str:
    """A point of the profile, which the model finds under number 2."""
    point = "Planted 400 trees"
    worked = Job(title="Gardener", employer="Example Farm", highlights=(point,))
    await save_user_fact(mailing.job.account_id, worked, database=mailing.database)
    return point


@pytest.mark.parametrize("by_itself", [False, True], ids=["read first", "automatic"])
async def test_only_an_email_that_is_read_first_has_sentences_of_the_ai(
    mailing: Mailing, use_model: UseModel, planted: str, by_itself: bool
) -> None:
    await mailing.send_automatically(turned_on=by_itself)
    use_model(drafted(("I have planted 400 trees.", [2])), reviewed(True))

    await mailing.write()

    content = (await mailing.view()).content
    assert content is not None
    assert ("I have planted 400 trees." in content.text.body) is not by_itself
    assert (f"- {planted}" in content.text.body) is by_itself
    assert await mailing.state() == ("approved" if by_itself else "to_check", None)


@pytest.mark.parametrize("by_itself", [False, True], ids=["turned on", "turned off"])
async def test_an_email_waits_when_the_choice_changes_while_it_is_written(
    mailing: Mailing, use_model: UseModel, planted: str, by_itself: bool
) -> None:
    await mailing.send_automatically(turned_on=by_itself)
    use_model(
        drafted(("I have planted 400 trees.", [2])),
        reviewed(True),
        meanwhile=lambda: mailing.send_automatically(turned_on=not by_itself),
    )

    await mailing.write()

    assert await mailing.state() == ("to_check", None)


async def test_the_agent_never_writes_to_one_address_twice_by_itself(
    mailing: Mailing, other_job: WantedJob
) -> None:
    await mailing.send_automatically()
    await mailing.apply_to(other_job)
    await mailing.write()
    shouted = MEERA.model_copy(update={"address": "MEERA@orchard.example"})
    await mailing.write(other_job, contact=shouted)

    assert await mailing.state() == ("approved", None)
    assert await mailing.state(other_job) == ("to_check", None)
    assert (await mailing.view(other_job)).written_to_before
