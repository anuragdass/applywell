from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime

import httpx2
import pytest
from sqlalchemy import func, update

from applywell.config import Settings
from applywell.db.applications import prepare_anew
from applywell.db.connection import Database
from applywell.db.models import ApplicationRecord, SubmissionRecord
from applywell.db.submissions import (
    approve,
    begin_sending,
    hold_back,
    load_submission,
    stop_submission,
)
from applywell.schemas.application_answers import Answered, ResumeAnswer, TextAnswer
from applywell.schemas.applications import SettledQuestion, WantedJob
from applywell.schemas.career import Skill
from applywell.schemas.form_entries import EntryProblem
from applywell.schemas.profile import FullName
from applywell.schemas.submission_states import SendingOutcome, Stop, StopReason
from applywell.schemas.submissions import SentAnswers, SubmissionClaim
from applywell.services.applications import ApplicationSentError
from applywell.services.profile import save_user_fact
from applywell.web.application_form import field_name
from applywell.web.routes import applications
from tests.db.test_autopilot import switch_on
from tests.db.test_submissions import approve_as_shown, claim, end, records
from tests.graphs.test_application import EMAIL, ai, prepare
from tests.services.application_answers.asking import asked, form
from tests.web.conftest import RunningApp
from tests.web.markup import elements
from tests.web.test_applications import (
    GENDER,
    OTHER_PERSON,
    RESUME,
    ask,
    change_path,
    close,
    headings,
    job,
    move_to_workday,
    path,
    save,
    want,
)
from tests.web.test_home import headline
from tests.web.test_skills import forget_skill

__all__ = ["ai", "job"]

type Bring = Callable[[SendingOutcome | Stop | None], Awaitable[None]]


@pytest.fixture
async def ready_job(database: Database, ai: Settings, job: WantedJob) -> WantedJob:
    await ask(database, ai, job, EMAIL)
    return job


@pytest.fixture
def bring(database: Database, ready_job: WantedJob) -> Bring:
    """Sends the application, up to what became of it."""

    async def to(outcome: SendingOutcome | Stop | None) -> None:
        assert await approve_as_shown(database, ready_job)
        claimed = await claim(database, ready_job)
        await begin(database, claimed)
        if outcome is not None:
            await end(database, claimed, outcome)

    return to


async def begin(database: Database, claimed: SubmissionClaim) -> None:
    async with database.unit_of_work() as session:
        basis = await load_submission(session, claimed)
        assert basis is not None
        sent = SentAnswers(
            form=basis.form,
            settled=basis.settled,
            facts=basis.facts,
            resume_name="Robin.pdf",
            finished_by_hand=claimed.attended,
        )
        assert await begin_sending(session, claimed, sent, per_day=10)


def offered(page: str) -> list[str]:
    return [
        item.attributes["value"] or ""
        for item in elements(page)
        if item.tag == "button" and item.attributes.get("name") == "action"
    ]


def seen(page: str) -> str:
    [value] = {
        item.attributes["value"] or ""
        for item in elements(page)
        if item.attributes.get("name") == "seen"
    }
    return value


async def act(
    client: httpx2.AsyncClient, token: str, wanted: WantedJob, action: str, **changes: str
) -> str:
    """The page afterwards."""
    page = (await client.get(path(wanted))).text
    entered = {"action": action, "seen": seen(page)} | changes
    response = await save(client, token, f"{path(wanted)}/sending", **entered)
    assert response.status_code == 303
    return (await client.get(response.headers["location"])).text


async def test_an_application_is_approved_and_taken_back(
    app: RunningApp, ready_job: WantedJob
) -> None:
    async with app.signed_in_client() as (client, token):
        before = (await client.get(path(ready_job))).text
        approved = await act(client, token, ready_job, "approve")
        withdrawn = await act(client, token, ready_job, "withdraw")

    assert "Waiting for your approval" in before
    assert "Nothing is sent before you say so." in before
    assert offered(before) == ["approve", "by_hand"]
    assert "You have approved this application." in approved
    assert "Being sent" in approved
    assert "At most 10 applications are sent in 24 hours" in approved
    assert offered(approved) == ["withdraw"]
    assert change_path(ready_job, EMAIL) in approved
    assert "Waiting for your approval" in withdrawn
    assert "not sent until you approve it again" in withdrawn


async def test_an_application_that_changed_is_shown_again_before_it_is_approved(
    app: RunningApp, database: Database, ready_job: WantedJob
) -> None:
    async with app.signed_in_client() as (client, token):
        old = seen((await client.get(path(ready_job))).text)
        await save(
            client, token, change_path(ready_job, EMAIL), **{field_name(EMAIL): "new@example.com"}
        )
        page = await act(client, token, ready_job, "approve", seen=old)

    assert "Nothing was done, because this application has changed." in page
    assert "new@example.com" in page
    assert offered(page) == ["approve", "by_hand"]
    assert await records(database) == []


@pytest.mark.parametrize("approved", [False, True])
async def test_nothing_can_be_sent_until_the_answers_were_looked_at_again(
    app: RunningApp, database: Database, ai: Settings, ready_job: WantedJob, *, approved: bool
) -> None:
    async with app.signed_in_client() as (client, token):
        if approved:
            await act(client, token, ready_job, "approve")
        await save_user_fact(ready_job.account_id, FullName(name="Robin Reed"), database=database)
        outdated = (await client.get(path(ready_job))).text
        listed = (await client.get("/applications/list")).text
        first = (await client.get("/")).text
        await prepare(database, ai, ready_job)
        again = (await client.get(path(ready_job))).text
        listed_again = (await client.get("/applications/list")).text
        first_again = (await client.get("/")).text

    assert "Something that its answers rest on has changed, such as your profile" in outdated
    assert offered(outdated) == (["withdraw"] if approved else ["by_hand"])
    assert ("so you are asked for it again" in outdated) is approved
    assert ("To approve again" in listed) is approved
    assert ("You approved this before" in again) is approved
    assert ("To approve again" in listed_again) is approved
    assert ("You approved this before" in first_again) is approved
    assert "Being prepared" in listed
    assert headline(first) == "Add your resume, then 1 more thing"
    assert "Getting the answers ready" in first
    assert offered(again) == ["approve", "by_hand"]


async def test_an_approval_that_ended_is_forgotten_once_it_is_given_again(
    app: RunningApp, database: Database, ai: Settings, ready_job: WantedJob
) -> None:
    async with app.signed_in_client() as (client, token):
        await act(client, token, ready_job, "approve")
        await save_user_fact(ready_job.account_id, FullName(name="Robin Reed"), database=database)
        await prepare(database, ai, ready_job)
        await act(client, token, ready_job, "approve")
        withdrawn = await act(client, token, ready_job, "withdraw")

    assert "Every question has an answer." in withdrawn
    assert "You approved this before" not in withdrawn


async def test_an_approval_that_comes_back_was_never_said_to_be_gone(
    app: RunningApp, database: Database, ready_job: WantedJob
) -> None:
    async with app.signed_in_client() as (client, token):
        await act(client, token, ready_job, "approve")
        await save_user_fact(ready_job.account_id, Skill(name="Pruning"), database=database)
        outdated = (await client.get(path(ready_job))).text
        await forget_skill(database, ready_job.account_id)
        as_before = (await client.get(path(ready_job))).text

    assert "Nothing is sent before that is done" in outdated
    assert "You have approved this application, and it is sent when" in as_before


async def test_an_approval_that_ended_is_named_while_the_application_is_prepared(
    app: RunningApp, database: Database, ready_job: WantedJob
) -> None:
    async with app.signed_in_client() as (client, token):
        await act(client, token, ready_job, "approve")
        async with database.unit_of_work() as session:
            await prepare_anew(session, ready_job.posting_id, ())
        preparing = (await client.get(path(ready_job))).text

    assert "so you are asked for it again" in preparing
    assert offered(preparing) == ["withdraw"]


async def test_an_approval_is_still_named_after_an_answer_was_changed(
    app: RunningApp, database: Database, ready_job: WantedJob
) -> None:
    async with app.signed_in_client() as (client, token):
        await act(client, token, ready_job, "approve")
        await save_user_fact(ready_job.account_id, FullName(name="Robin Reed"), database=database)
        await save(
            client, token, change_path(ready_job, EMAIL), **{field_name(EMAIL): "new@example.com"}
        )
        page = (await client.get(path(ready_job))).text

    assert "so you are asked for it again" in page


async def test_autopilot_decides_again_about_what_it_had_approved(
    app: RunningApp, database: Database, ready_job: WantedJob
) -> None:
    async with database.unit_of_work() as session:
        await hold_back(session, ready_job, held=False)
        assert await approve(session, ready_job, by_agent=True)
    await save_user_fact(ready_job.account_id, FullName(name="Robin Reed"), database=database)
    async with app.signed_in_client() as (client, _):
        page = (await client.get(path(ready_job))).text

    assert "Autopilot then decides again whether it is sent." in page
    assert offered(page) == ["withdraw"]


async def test_what_autopilot_approved_can_be_stopped_while_it_is_prepared_again(
    app: RunningApp, database: Database, ready_job: WantedJob
) -> None:
    async with database.unit_of_work() as session:
        await hold_back(session, ready_job, held=False)
        assert await approve(session, ready_job, by_agent=True)
        await prepare_anew(session, ready_job.posting_id, ())
    async with app.signed_in_client() as (client, token):
        page = (await client.get(path(ready_job))).text
        await act(client, token, ready_job, "withdraw")
        stopped = (await client.get(path(ready_job))).text
        listed = (await client.get("/applications/list")).text

    assert "Autopilot then decides again whether it is sent." in page
    assert offered(page) == ["withdraw"]
    assert await records(database) == []
    assert "it is not sent before you approve it" in stopped
    assert "unless autopilot is on" not in stopped
    assert "Not sent before you approve it" in listed


async def test_what_is_held_back_says_so_before_it_is_prepared_again(
    app: RunningApp, database: Database, ready_job: WantedJob
) -> None:
    async with database.unit_of_work() as session:
        await hold_back(session, ready_job, held=False)
        assert await approve(session, ready_job, by_agent=True)
    await save_user_fact(ready_job.account_id, FullName(name="Robin Reed"), database=database)
    async with app.signed_in_client() as (client, token):
        await act(client, token, ready_job, "withdraw")
        page = (await client.get(path(ready_job))).text
        listed = (await client.get("/applications/list")).text

    assert "It is then not sent before you approve it." in page
    assert "Not sent before you approve it" in listed


@pytest.mark.parametrize("by_agent", [True, False])
async def test_what_could_not_be_sent_waits_for_the_person_from_the_moment_something_changes(
    app: RunningApp, database: Database, ready_job: WantedJob, *, by_agent: bool
) -> None:
    await switch_on(database, ready_job.account_id)
    async with database.unit_of_work() as session:
        await hold_back(session, ready_job, held=False)
        assert await approve(session, ready_job, by_agent=by_agent)
    claimed = await claim(database, ready_job)
    await begin(database, claimed)
    await end(database, claimed, Stop(reason="captcha"))
    await save_user_fact(ready_job.account_id, FullName(name="Robin Reed"), database=database)
    async with app.signed_in_client() as (client, _):
        outdated = (await client.get(path(ready_job))).text
        listed = (await client.get("/applications/list")).text
        async with database.unit_of_work() as session:
            await session.execute(
                update(ApplicationRecord).values(state="preparing", next_step_at=func.now())
            )
        preparing = (await client.get(path(ready_job))).text

    assert "It is then not sent before you approve it." in outdated
    assert "Autopilot then decides again" not in outdated
    assert "Not sent before you approve it" in listed
    assert "it is not sent before you approve it" in preparing
    assert "unless autopilot is on" not in preparing


async def test_what_is_being_sent_stays_so_when_the_profile_changes(
    app: RunningApp, database: Database, ready_job: WantedJob, bring: Bring
) -> None:
    await bring(None)
    await save_user_fact(ready_job.account_id, FullName(name="Robin Reed"), database=database)
    async with app.signed_in_client() as (client, _):
        page = (await client.get(path(ready_job))).text

    assert "It is being sent right now." in page


async def test_changing_an_answer_takes_the_approval_back(
    app: RunningApp, database: Database, ready_job: WantedJob
) -> None:
    async with app.signed_in_client() as (client, token):
        await act(client, token, ready_job, "approve")
        await save(
            client, token, change_path(ready_job, EMAIL), **{field_name(EMAIL): "new@example.com"}
        )
        page = (await client.get(path(ready_job))).text

    assert "Waiting for your approval" in page
    assert await records(database) == []


async def test_what_was_sent_is_shown_as_it_was_and_can_no_longer_be_changed(
    app: RunningApp, database: Database, ready_job: WantedJob
) -> None:
    async with app.signed_in_client() as (client, token):
        await act(client, token, ready_job, "approve")
        claimed = await claim(database, ready_job)
        await begin(database, claimed)
        sending = (await client.get(path(ready_job))).text
        await end(database, claimed, "sent")
        await save_user_fact(ready_job.account_id, FullName(name="Someone Else"), database=database)
        await close(database, ready_job)
        sent = (await client.get(path(ready_job))).text
        late = await save(
            client, token, change_path(ready_job, EMAIL), **{field_name(EMAIL): "new@example.com"}
        )
        listed = (await client.get("/applications/list")).text

    today = datetime.now(UTC)
    assert "It is being sent right now." in sending
    assert f"This application was sent on {today.day} {today:%B}" in sent
    assert "What was sent" in sent
    assert "/change?" not in sending + sent
    assert offered(sending) == offered(sent) == []
    assert late.headers["location"].endswith("?said=settled")
    assert headings(listed) == ["Sent"]


async def test_an_answer_that_comes_during_the_click_is_not_saved(
    app: RunningApp, ready_job: WantedJob, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def after_the_click(*_: object, **__: object) -> None:
        raise ApplicationSentError

    monkeypatch.setattr(applications, "answer_questions", after_the_click)
    async with app.signed_in_client() as (client, token):
        response = await save(
            client, token, change_path(ready_job, EMAIL), **{field_name(EMAIL): "new@example.com"}
        )

    assert response.headers["location"].endswith("?said=settled")


async def test_the_resume_that_was_sent_is_named(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, EMAIL)
    assert await approve_as_shown(database, job)
    answer = Answered(question_id=RESUME.id, value=ResumeAnswer(), origin="resume")
    sent = SentAnswers(
        form=form(RESUME),
        settled=(SettledQuestion(outcome=answer, facts_key=""),),
        facts=(),
        resume_name="Robin.pdf",
    )
    claimed = await claim(database, job)
    async with database.unit_of_work() as session:
        assert await begin_sending(session, claimed, sent, per_day=10)
    async with app.signed_in_client() as (client, _):
        page = (await client.get(path(job))).text

    assert "Robin.pdf" in page


async def test_a_sent_answer_from_when_the_ai_still_answered_stays_readable(
    app: RunningApp, database: Database, ready_job: WantedJob
) -> None:
    assert await approve_as_shown(database, ready_job)
    answer = Answered(question_id=EMAIL.id, value=TextAnswer(text="Because."), origin="model")
    sent = SentAnswers(
        form=form(EMAIL),
        settled=(SettledQuestion(outcome=answer, facts_key=""),),
        facts=(),
        resume_name=None,
    )
    claimed = await claim(database, ready_job)
    async with database.unit_of_work() as session:
        assert await begin_sending(session, claimed, sent, per_day=10)
    async with app.signed_in_client() as (client, _):
        response = await client.get(path(ready_job))

    assert response.status_code == 200
    assert "Because." in response.text
    assert "Written by the AI from your profile" in response.text


@pytest.mark.parametrize(
    ("action", "expected"),
    [("arrived", ("Sent", [])), ("not_arrived", ("Could not be sent", ["approve", "by_hand"]))],
)
async def test_the_person_settles_what_the_page_did_not_say(
    app: RunningApp,
    ready_job: WantedJob,
    bring: Bring,
    action: str,
    expected: tuple[str, list[str]],
) -> None:
    await bring("unconfirmed")
    async with app.signed_in_client() as (client, token):
        before = (await client.get(path(ready_job))).text
        after = await act(client, token, ready_job, action)

    assert "Check whether it arrived" in before
    assert "What was sent" in before
    assert offered(before) == ["arrived", "not_arrived"]
    heading, choices = expected
    assert heading in headings(after)
    assert offered(after) == choices


STOPS: Mapping[StopReason, str] = {
    "page_differs": "could not be filled in completely",
    "form_gone": "no longer has a form",
    "page_failed": "did not work",
    "no_reaction": "did nothing when its button to send was pressed",
    "security_code": "a code that it sends to your email address",
    "captcha": "a check that only a person can do",
    "answers_refused": "did not accept every answer",
    "file_refused": "did not accept the file of your resume",
    "refused": "did not say why",
    "not_arrived": "has not arrived",
    "not_finished": "was closed before the application was sent",
}
NOT_BY_THE_PERSON = ("form_gone", "page_failed", "file_refused", "not_arrived")


@pytest.mark.parametrize(("reason", "words"), STOPS.items())
async def test_a_stop_says_what_happened_and_what_can_be_done(
    app: RunningApp, ready_job: WantedJob, bring: Bring, reason: StopReason, words: str
) -> None:
    await bring(Stop(reason=reason))
    async with app.signed_in_client() as (client, token):
        page = (await client.get(path(ready_job))).text
        again = await act(client, token, ready_job, "approve")

    assert "Could not be sent" in page
    assert words in page
    assert "The employer has not received your application." in page
    by_the_person = set() if reason in NOT_BY_THE_PERSON else {"finish"}
    assert set(offered(page)) == {"approve", "by_hand"} | by_the_person
    assert ('href="/profile/resume"' in page) == (reason == "file_refused")
    assert "Being sent" in again


async def test_a_stop_names_the_questions_and_what_the_page_offers(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, EMAIL, GENDER.model_copy(update={"required": False}))
    assert await approve_as_shown(database, job)
    problems = (
        EntryProblem(question_id=GENDER.id, obstacle="not_offered", offered=("Woman", "X & Y")),
        EntryProblem(question_id="new", obstacle="unanswered", asked="Do you have a licence?"),
        EntryProblem(question_id="newer", obstacle="unanswered"),
    )
    async with database.unit_of_work() as session:
        await stop_submission(
            session, await claim(database, job), Stop(reason="page_differs", problems=problems)
        )
    async with app.signed_in_client() as (client, _):
        page = (await client.get(path(job))).text

    assert "The page does not offer your answer. It offers:" in page
    assert "X &amp; Y" in page
    assert "Do you have a licence?" in page
    assert "A question with no text on the employer&#39;s page" in page
    assert page.count(f'href="{change_path(job, GENDER)}"') == 2


async def test_an_uncertain_place_leads_to_the_state_in_the_profile(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    home = asked("Location", kind="location", field="location", required=False)
    await ask(database, ai, job, EMAIL, home)
    assert await approve_as_shown(database, job)
    austins = ("Austin, TX, USA", "Austin, MN, USA")
    unclear = EntryProblem(question_id="location", obstacle="not_offered", offered=austins)
    async with database.unit_of_work() as session:
        await stop_submission(
            session, await claim(database, job), Stop(reason="page_differs", problems=(unclear,))
        )
    async with app.signed_in_client() as (client, _):
        page = (await client.get(path(job))).text

    assert "It helps to add your state or region to your profile. It offers:" in page
    assert all(austin in page for austin in austins)
    assert page.count(f'href="{change_path(job, home)}"') == 2


async def test_an_application_by_hand_is_recorded_and_undone(
    app: RunningApp, ready_job: WantedJob
) -> None:
    async with app.signed_in_client() as (client, token):
        done = await act(client, token, ready_job, "by_hand")
        listed = (await client.get("/applications/list")).text
        undone = await act(client, token, ready_job, "not_by_hand")

    assert "that you have applied yourself." in done
    assert "Answers for this application" not in done
    assert "What was sent" not in done
    assert offered(done) == ["not_by_hand"]
    assert "By you, " in listed
    assert "Waiting for your approval" in undone


async def test_a_job_behind_an_account_is_applied_for_by_the_person(
    app: RunningApp, database: Database, job: WantedJob
) -> None:
    await move_to_workday(database, job)
    async with app.signed_in_client() as (client, token):
        before = (await client.get(path(job))).text
        after = await act(client, token, job, "by_hand")

    assert "wants you to have an account" in before
    assert offered(before) == ["by_hand"]
    assert offered(after) == ["not_by_hand"]


async def test_a_job_whose_form_cannot_be_read_can_be_applied_for_by_hand(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, asked("Portfolio", "file", field="question_file"))
    async with app.signed_in_client() as (client, token):
        before = (await client.get(path(job))).text
        after = await act(client, token, job, "by_hand")

    assert offered(before) == ["by_hand"]
    assert "Sent" in headings(after)


async def test_home_leads_to_the_most_pressing_thing_first(
    app: RunningApp, database: Database, ai: Settings, ready_job: WantedJob, bring: Bring
) -> None:
    async with app.signed_in_client() as (client, _):
        ready = headline((await client.get("/")).text)
        await bring("unconfirmed")
        other = await want(app, database, "Baker")
        await ask(database, ai, other, EMAIL)
        unconfirmed = headline((await client.get("/")).text)
        async with database.unit_of_work() as session:
            await session.execute(
                update(SubmissionRecord).values(
                    state="stopped", stop=Stop(reason="captcha").model_dump(mode="json")
                )
            )
        stopped = headline((await client.get("/")).text)

    assert ready.startswith("One application to approve")
    assert unconfirmed.startswith("One application to check")
    assert stopped.startswith("One application to look at")


@pytest.mark.parametrize("action", ["approve", "by_hand", "withdraw"])
async def test_nobody_decides_on_the_application_of_another_account(
    app: RunningApp, database: Database, ready_job: WantedJob, action: str
) -> None:
    async with app.signed_in_client() as (client, _):
        version = seen((await client.get(path(ready_job))).text)
    await app.complete_setup(OTHER_PERSON)
    async with app.signed_in_client(OTHER_PERSON) as (client, token):
        response = await save(
            client, token, f"{path(ready_job)}/sending", action=action, seen=version
        )
        if response.status_code == 303:
            response = await client.get(response.headers["location"])

    assert response.status_code == 404
    assert await records(database) == []


async def test_nothing_is_approved_without_the_token_of_the_session(
    app: RunningApp, database: Database, ready_job: WantedJob
) -> None:
    async with app.signed_in_client() as (client, _):
        version = seen((await client.get(path(ready_job))).text)
        response = await save(
            client, "forged", f"{path(ready_job)}/sending", action="approve", seen=version
        )

    assert response.status_code == 403
    assert await records(database) == []


@pytest.mark.parametrize("sent", [{"action": "delete", "seen": "x"}, {"action": "approve"}, {}])
async def test_an_unknown_action_is_refused(
    app: RunningApp, database: Database, ready_job: WantedJob, sent: dict[str, str]
) -> None:
    async with app.signed_in_client() as (client, token):
        response = await save(client, token, f"{path(ready_job)}/sending", **sent)

    assert response.status_code == 422
    assert await records(database) == []
