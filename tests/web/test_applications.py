import json
from html import unescape
from uuid import UUID, uuid4

import httpx2
import pytest
from sqlalchemy import func, select, update

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.models import ApplicationRecord, JobBoardRecord, JobPostingRecord
from applywell.schemas.application_answers import (
    Answered,
    ChoiceAnswer,
    ForThePerson,
    LeftEmpty,
    TextAnswer,
)
from applywell.schemas.application_forms import AnswerField, Choice, Question
from applywell.schemas.applications import WantedJob
from applywell.schemas.career import Education, Job
from applywell.schemas.profile import FullName, Residence
from applywell.services.applications import list_answers_for_all_jobs, read_application
from applywell.services.job_decisions import decide_on_job
from applywell.services.profile import save_user_fact
from applywell.web.application_form import AGREED, LEAVE_EMPTY, ONLY, field_name
from tests.graphs.test_application import EMAIL, LIVES, NEAR, TODAY, ai, ask_in_form, prepare, state
from tests.services.application_answers.asking import asked
from tests.services.application_answers.test_by_model import drafted, reviewed, text
from tests.services.resume_facts.fake_model import UseModel
from tests.services.test_open_jobs import add_board, add_job, decide
from tests.web.conftest import RunningApp
from tests.web.markup import Element, element, elements

__all__ = ["ai"]

OTHER_PERSON = "other@example.com"
PRONOUNS = asked("Pronouns", field="question_pronouns")
NICKNAME = asked("Preferred pronouns, if any", field="question_nickname", required=False)
NOTICE = asked("Notice period", field="question_notice")
PAY = asked("What salary do you expect?", "long_text", field="question_pay")
AGREE = asked("I agree to the privacy notice", "consent", field="question_agree").model_copy(
    update={"description": "The notice is kept for a year."}
)
GENDER = asked("Gender", field="question_gender").model_copy(
    update={
        "kind": "single_choice",
        "choices": (
            Choice(id="1", label="Woman"),
            Choice(id="2", label="Man"),
            Choice(id="3", label="Other", takes_free_text=True),
        ),
    }
)
FULL_NAME = asked("Full name", field="name", required=False)
RESUME = asked("Resume/CV", "file", field="resume")
COVER_LETTER = asked("Cover letter", "file", field="cover_letter").model_copy(
    update={"alternatives": (AnswerField(id="cover_letter_text", kind="long_text"),)}
)


@pytest.fixture
async def job(app: RunningApp, database: Database) -> WantedJob:
    await app.complete_setup()
    return await want(app, database, "Gardener")


async def want(app: RunningApp, database: Database, title: str) -> WantedJob:
    account_id = await app.create_account()
    board_id = await add_board(database, f"board-{uuid4()}", "Example Orchard")
    posting_id = await add_job(database, board_id, title)
    await decide(database, account_id, posting_id, "apply")
    return WantedJob(account_id=account_id, posting_id=posting_id)


async def ask(database: Database, ai: Settings, job: WantedJob, *questions: Question) -> None:
    await ask_in_form(database, job.posting_id, *questions)
    await prepare(database, ai, job)


@pytest.fixture
async def asked_job(database: Database, ai: Settings, job: WantedJob) -> WantedJob:
    await ask(database, ai, job, GENDER, PRONOUNS, PAY)
    return job


async def close(database: Database, job: WantedJob) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            update(JobPostingRecord)
            .where(JobPostingRecord.id == job.posting_id)
            .values(closed_at=func.now())
        )


async def move_to_workday(database: Database, job: WantedJob) -> None:
    board_id = (
        select(JobPostingRecord.board_id)
        .where(JobPostingRecord.id == job.posting_id)
        .scalar_subquery()
    )
    async with database.unit_of_work() as session:
        await session.execute(
            update(JobBoardRecord)
            .where(JobBoardRecord.id == board_id)
            .values(platform="workday", name="orchard/Careers", region="wd5")
        )


CHANGE = "change-form"


def path(job: WantedJob) -> str:
    return f"/applications/{job.posting_id}"


def change_path(job: WantedJob, question: Question) -> str:
    return f"{path(job)}/change?question={question.id}"


def headings(page: str) -> list[str]:
    return [part.split("</h2>")[0].split(">")[-1].strip() for part in page.split("<h2")[1:]]


def named(page: str, name: str) -> list[Element]:
    return [one for one in elements(page) if one.attributes.get("name") == name]


def names(page: str) -> set[str]:
    return {
        item.attributes["name"] or ""
        for item in elements(page)
        if (item.attributes.get("name") or "").startswith("question-")
    }


def seen_profile(page: str) -> dict[str, str]:
    return {
        name: item.attributes["value"] or ""
        for item in elements(page)
        if (name := item.attributes.get("name")) == "profile_version"
    }


async def save(
    client: httpx2.AsyncClient, token: str, where: str, **answers: str
) -> httpx2.Response:
    """With the profile as it is now, unless another one was seen. A form for one answer is sent to
    where it says itself."""
    page = (await client.get(where.removesuffix("?back=home"))).text
    [action, *_] = [
        *(one.attributes["action"] for one in elements(page) if one.attributes.get("id") == CHANGE),
        where,
    ]
    assert action
    return await client.post(
        unescape(action), data={"csrf_token": token, **seen_profile(page), **answers}
    )


async def said(database: Database, job: WantedJob, question: Question) -> object:
    view = await read_application(job.account_id, job.posting_id, database=database)
    [outcome] = [one.outcome for one in view.questions if one.question.id == question.id]
    return outcome


async def test_without_applications_the_page_says_where_they_come_from(app: RunningApp) -> None:
    await app.complete_setup()
    async with app.signed_in_client() as (client, _):
        page = (await client.get("/applications")).text

    assert "No applications yet" in page
    assert 'href="/jobs"' in page
    [current] = [item for item in elements(page) if item.attributes.get("aria-current") == "page"]
    assert current.attributes["href"] == "/applications"


async def test_applications_are_grouped_and_what_waits_for_the_person_comes_first(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    ready, unread, closed = [await want(app, database, title) for title in ("Baker", "Cook", "Vet")]
    await ask(database, ai, job, PRONOUNS, AGREE)
    await ask(database, ai, ready, EMAIL)
    await close(database, closed)
    async with app.signed_in_client() as (client, _):
        page = (await client.get("/applications")).text
        again = (await client.get("/applications/list")).text

    assert headings(again) == [
        "Needs your answers",
        "Waiting for your approval",
        "Being prepared",
        "No longer open",
    ]
    assert "2 questions" in page
    for wanted in (job, ready, unread, closed):
        assert f'href="{path(wanted)}"' in page
    assert "needs_you" not in page
    assert "<html" not in again


async def test_a_job_whose_form_is_not_read_yet_asks_nothing(
    app: RunningApp, job: WantedJob
) -> None:
    async with app.signed_in_client() as (client, _):
        page = (await client.get(path(job))).text

    assert "Being prepared" in page
    assert "answers-form" not in page


async def test_a_form_that_cannot_be_filled_in_names_the_question(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS, asked("Portfolio", "file", field="question_file"))
    async with app.signed_in_client() as (client, _):
        page = (await client.get(path(job))).text

    assert "cannot fill in the question “Portfolio”" in page
    assert names(page) == set()


async def test_every_kind_of_open_question_is_answered_in_one_go(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS, GENDER, PAY, AGREE)
    async with app.signed_in_client() as (client, token):
        page = (await client.get(path(job))).text
        answers = {
            field_name(PRONOUNS): " they/them ",
            field_name(GENDER): "3",
            f"{field_name(GENDER)}-beside": "Non-binary",
            field_name(PAY): "It depends\r\non the hours",
            field_name(AGREE): AGREED,
        }
        response = await save(client, token, path(job), **answers)
        saved = (await client.get(response.headers["location"])).text

    assert "4 questions are open." in page
    assert "The notice is kept for a year." in page
    assert response.status_code == 303
    assert "Your answers are saved." in saved
    assert "Every question has an answer." in saved
    assert "Your answer" in saved
    assert "Non-binary" in saved
    outcome = await said(database, job, PAY)
    assert isinstance(outcome, Answered)
    assert outcome.value == TextAnswer(text="It depends\non the hours")
    outcome = await said(database, job, GENDER)
    assert isinstance(outcome, Answered)
    assert outcome.value == ChoiceAnswer(choice_ids=("3",), free_text="Non-binary")


async def test_what_is_not_filled_in_yet_stays_open(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS, PAY)
    async with app.signed_in_client() as (client, token):
        await save(client, token, path(job), **{field_name(PRONOUNS): "they/them"})
        rest = (await client.get(path(job))).text
        nothing = await save(client, token, path(job), **{field_name(PAY): "  "})
        told = (await client.get(nothing.headers["location"])).text

    assert "1 question is open." in rest
    assert field_name(PAY) in names(rest)
    assert field_name(PRONOUNS) not in names(rest)
    assert "Nothing was filled in, so nothing was saved." in told


@pytest.mark.parametrize(
    ("answers", "complaint"),
    [
        (
            {field_name(GENDER): "3"},
            f'#{field_name(GENDER)}-beside">Write what you mean by “Other”.',
        ),
        ({field_name(GENDER): "9"}, "Choose one of the answers in the list."),
        (
            {field_name(GENDER): "1", f"{field_name(GENDER)}-beside": "Agender"},
            "You wrote something beside “Other”.",
        ),
        (
            {field_name(PRONOUNS): "x" * 1001},
            "This is 1 character too long. Shorten it to 1,000 characters.",
        ),
    ],
)
async def test_a_mistake_saves_nothing_and_keeps_what_was_entered(
    app: RunningApp, asked_job: WantedJob, answers: dict[str, str], complaint: str
) -> None:
    async with app.signed_in_client() as (client, token):
        response = await save(
            client, token, path(asked_job), **{field_name(PAY): "Ask me"} | answers
        )
        still_open = (await client.get(path(asked_job))).text

    assert response.status_code == 422
    assert complaint in response.text
    assert "Ask me" in response.text
    assert "3 questions are open." in still_open


@pytest.mark.parametrize("change", [False, True])
async def test_a_profile_that_changed_under_the_open_page_is_said_and_nothing_is_lost(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob, *, change: bool
) -> None:
    town = asked("Town", field="town")
    await ask_in_form(database, job.posting_id, town, PRONOUNS)
    await prepare(database, ai, job, with_model=False)
    where = change_path(job, town) if change else path(job)
    async with app.signed_in_client() as (client, token):
        seen = seen_profile((await client.get(where)).text)
        await state(Residence(city="Dallas", country="US"), database, job)
        refused = await save(client, token, where, **seen, **{field_name(town): "Austin"})
        again = seen_profile(refused.text)
        saved = await save(client, token, where, **again, **{field_name(town): "Dallas"})

    assert refused.status_code == 422
    assert "your profile has changed since this page was opened" in refused.text
    assert 'value="Austin"' in refused.text
    assert "notice--warning" in refused.text
    assert "<title>Not saved" in refused.text
    assert saved.status_code == 303


@pytest.mark.parametrize("change", [False, True])
async def test_a_mistake_does_not_hide_that_the_profile_has_changed(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob, *, change: bool
) -> None:
    years = asked("Years", "number", field="years")
    await ask_in_form(database, job.posting_id, years)
    await prepare(database, ai, job, with_model=False)
    where = change_path(job, years) if change else path(job)
    async with app.signed_in_client() as (client, token):
        seen = seen_profile((await client.get(where)).text)
        await state(Residence(city="Dallas", country="US"), database, job)
        mistaken = await save(client, token, where, **seen, **{field_name(years): "a few"})
        again = seen_profile(mistaken.text)
        refused = await save(client, token, where, **again, **{field_name(years): "4"})

    assert "Not saved" in mistaken.text
    assert "your profile has changed since this page was opened" in refused.text
    assert isinstance(await said(database, job, years), ForThePerson)


async def test_studies_without_a_level_lead_to_the_profile(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await state(Education(institution="Hillside College", degree="B.Tech"), database, job)
    await ask(database, ai, job, asked("Education", "education_history", required=False))
    async with app.signed_in_client() as (client, _):
        page = (await client.get(path(job))).text
        profile = (await client.get("/profile/check")).text

    assert "This application asks for your studies and the level of each degree" in page
    assert 'href="/profile/check"' in page
    assert "Level: not said yet" in profile


async def test_an_answer_counts_for_other_applications_only_while_that_is_ticked(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS, GENDER, AGREE)
    everywhere = f"{field_name(PRONOUNS)}-everywhere"
    async with app.signed_in_client() as (client, token):
        page = (await client.get(path(job))).text
        answers = {
            field_name(PRONOUNS): "they/them",
            everywhere: "yes",
            field_name(GENDER): "1",
            field_name(AGREE): AGREED,
            f"{field_name(AGREE)}-everywhere": "yes",
        }
        await save(client, token, path(job), **answers)

    assert "checked" in element(page, everywhere).attributes
    assert f"{field_name(AGREE)}-everywhere" not in names(page)
    kept = await list_answers_for_all_jobs(job.account_id, today=TODAY, database=database)
    assert [one.given.label for one in kept] == ["Pronouns"]


async def test_a_suggestion_waits_with_its_reasons_until_the_person_saves_it(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob, use_model: UseModel
) -> None:
    await state(Residence(city="Leeds", country="GB"), database, job)
    use_model(drafted(text("Leeds", LIVES)), reviewed(True))
    await ask(database, ai, job, NEAR)
    async with app.signed_in_client() as (client, token):
        page = (await client.get(path(job))).text
        before = await said(database, job, NEAR)
        response = await save(client, token, path(job), **{field_name(NEAR): "York"})
        saved = (await client.get(response.headers["location"])).text

    assert "1 question is open." in page
    assert element(page, field_name(NEAR)).attributes["value"] == "Leeds"
    assert "Suggested by the AI. Change it if it is not right." in page
    assert "What it is based on" in page
    assert isinstance(before, ForThePerson)
    assert "York" in saved
    assert "Suggested by the AI" not in saved


async def test_a_suggestion_keeps_its_reasons_while_another_answer_is_corrected(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob, use_model: UseModel
) -> None:
    await state(Residence(city="Leeds", country="GB"), database, job)
    use_model(drafted(text("Leeds", LIVES)), reviewed(True))
    await ask(database, ai, job, NEAR, GENDER)
    wrong = {field_name(GENDER): "not offered"}
    async with app.signed_in_client() as (client, token):
        kept = await save(client, token, path(job), **wrong, **{field_name(NEAR): " Leeds "})
        changed = await save(client, token, path(job), **wrong, **{field_name(NEAR): "York"})

    assert (kept.status_code, changed.status_code) == (422, 422)
    assert "Suggested by the AI" in kept.text
    assert "What it is based on" in kept.text
    assert "Suggested by the AI" not in changed.text


async def test_an_optional_suggestion_is_named_and_stays_out_until_it_is_saved(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob, use_model: UseModel
) -> None:
    optional = NEAR.model_copy(update={"required": False})
    await state(Residence(city="Leeds", country="GB"), database, job)
    use_model(drafted(text("Leeds", LIVES)), reviewed(True))
    await ask(database, ai, job, EMAIL, optional)
    async with app.signed_in_client() as (client, token):
        page = (await client.get(path(job))).text
        form = (await client.get(change_path(job, optional))).text
        before = await said(database, job, optional)
        await save(client, token, change_path(job, optional), **{field_name(NEAR): "Leeds"})

    assert "Left empty. The AI suggests an answer." in page
    assert "See the suggestion" in page
    assert element(form, field_name(NEAR)).attributes["value"] == "Leeds"
    assert isinstance(before, LeftEmpty)
    assert isinstance(await said(database, job, optional), Answered)


async def test_an_answer_from_the_profile_is_not_kept_as_said_once_the_profile_has_changed(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await state(FullName(name="Robin Reed"), database, job)
    await ask(database, ai, job, FULL_NAME)
    name = field_name(FULL_NAME)
    async with app.signed_in_client() as (client, token):
        before = (await client.get(change_path(job, FULL_NAME))).text
        await state(FullName(name="Robin Rowe"), database, job)
        after = (await client.get(change_path(job, FULL_NAME))).text
        untouched = await save(client, token, change_path(job, FULL_NAME), **{name: ""})
        kept = await said(database, job, FULL_NAME)

    assert element(before, name).attributes["value"] == "Robin Reed"
    assert element(after, name).attributes.get("value", "") == ""
    assert "Your profile has changed, so this answer is looked at again." in after
    assert "looked at again" not in before
    assert "(optional)" not in after
    assert untouched.status_code == 422
    assert untouched.text.count("looked at again") == 1
    assert element(untouched.text, name).attributes["aria-invalid"] == "true"
    assert "This question needs an answer." in untouched.text
    assert isinstance(kept, Answered)
    assert kept.origin == "profile"


async def test_a_needed_answer_can_be_changed_but_not_emptied(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, EMAIL)
    async with app.signed_in_client() as (client, token):
        response = await save(client, token, change_path(job, EMAIL), **{field_name(EMAIL): ""})

    assert response.status_code == 422
    assert "This question needs an answer." in response.text


async def test_an_optional_answer_can_be_filled_in_and_emptied_again(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    optional = GENDER.model_copy(update={"required": False})
    await ask(database, ai, job, EMAIL, optional)
    name = field_name(optional)
    async with app.signed_in_client() as (client, token):
        page = (await client.get(path(job))).text
        await save(client, token, change_path(job, optional), **{name: "1"})
        filled = await said(database, job, optional)
        await save(client, token, change_path(job, optional), **{name: LEAVE_EMPTY})

    assert "Not needed, and left empty" in page
    assert isinstance(filled, Answered)
    emptied = await said(database, job, optional)
    assert isinstance(emptied, LeftEmpty)
    assert emptied.by_the_person


async def test_a_missing_resume_is_added_in_the_profile_and_a_letter_is_typed_here(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, RESUME, COVER_LETTER)
    async with app.signed_in_client() as (client, _):
        page = (await client.get(path(job))).text
        refused = await client.get(change_path(job, RESUME))

    assert 'href="/profile/resume"' in page
    assert names(page) == {field_name(COVER_LETTER)}
    assert refused.status_code == 404


async def test_a_closed_job_keeps_its_answers_and_offers_no_change(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, EMAIL, PRONOUNS)
    await close(database, job)
    async with app.signed_in_client() as (client, token):
        page = (await client.get(path(job))).text
        late = await save(client, token, path(job), **{field_name(PRONOUNS): "they/them"})
        change = await save(client, token, change_path(job, EMAIL), **{field_name(EMAIL): "a@b.c"})

    assert "These jobs closed before you applied." not in page
    assert "This job closed before you applied." in page
    assert "/change?" not in page
    assert late.headers["location"].endswith("?said=settled")
    assert change.headers["location"].endswith("?said=settled")


def what_is_shown(page: str) -> dict[str, str]:
    """What the page sends along when it asks for news."""
    after = page[page.index('id="application-shown"') :]
    fields = [item.attributes for item in elements(after[: after.index("</div>")])]
    return {field["name"] or "": field["value"] or "" for field in fields if "name" in field}


async def test_live_news_replaces_a_page_only_when_nothing_is_typed_on_it(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    async with app.signed_in_client() as (client, _):
        page = (await client.get(path(job))).text
        news = element(page, "application-news").attributes["hx-get"] or ""
        unchanged = await client.get(news, params=what_is_shown(page))
        await ask(database, ai, job, PRONOUNS)
        changed = await client.get(news, params=what_is_shown(page))
        typing = what_is_shown(changed.text)
        same = await client.get(news, params=typing)
        await save_user_fact(job.account_id, FullName(name="Robin Example"), database=database)
        await ask(database, ai, await again(database, job), PRONOUNS, PAY)
        told = await client.get(news, params=typing)

    assert (unchanged.status_code, same.status_code) == (204, 204)
    assert changed.headers["hx-retarget"] == "#application-body"
    assert typing["typing"] == "true"
    assert "hx-retarget" not in told.headers
    assert "This page has changed since you opened it. Save your answers first" in told.text


async def again(database: Database, job: WantedJob) -> WantedJob:
    await decide_on_job(job.account_id, job.posting_id, "undo", database=database)
    await decide(database, job.account_id, job.posting_id, "apply")
    return job


@pytest.mark.parametrize("suffix", ["", "/news?seen=x", "/change?question=email"])
async def test_nobody_reaches_the_application_of_another_account(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob, suffix: str
) -> None:
    await ask(database, ai, job, EMAIL)
    await app.complete_setup(OTHER_PERSON)
    async with app.signed_in_client(OTHER_PERSON) as (client, token):
        shown = await client.get(path(job) + suffix)
        saved = await save(client, token, path(job), **{field_name(EMAIL): "x@example.com"})
        listed = (await client.get("/applications")).text

    assert shown.status_code == 404
    assert saved.status_code == 404
    assert "Gardener" not in listed


@pytest.mark.parametrize("question", ["", "nothing", "x\x00y"])
async def test_an_unknown_question_is_not_found(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob, question: str
) -> None:
    await ask(database, ai, job, EMAIL)
    async with app.signed_in_client() as (client, _):
        response = await client.get(f"{path(job)}/change", params={"question": question})

    assert response.status_code == 404


async def test_answers_are_saved_only_with_the_token_of_the_session(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS)
    async with app.signed_in_client() as (client, _):
        response = await save(client, "forged", path(job), **{field_name(PRONOUNS): "they/them"})
        page = (await client.get(path(job))).text

    assert response.status_code == 403
    assert "1 question is open." in page


async def test_the_longest_answer_is_taken_and_a_longer_one_is_explained(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PAY)
    async with app.signed_in_client() as (client, token):
        longer = await save(client, token, path(job), **{field_name(PAY): "नौ" * 2501})
        longest = await save(client, token, path(job), **{field_name(PAY): "नौ" * 2500})

    assert longer.status_code == 422
    assert "Shorten it to 5,000 characters." in longer.text
    assert longest.status_code == 303


async def test_remembered_answers_are_seen_and_removed_in_the_profile(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS)
    async with app.signed_in_client() as (client, token):
        before = (await client.get("/profile")).text
        name = field_name(PRONOUNS)
        await save(client, token, path(job), **{name: "they/them", f"{name}-everywhere": "yes"})
        profile = (await client.get("/profile")).text
        page = (await client.get("/profile/answers")).text
        [removal] = [
            item.attributes["action"] or ""
            for item in elements(page)
            if item.tag == "form" and "/remove" in (item.attributes.get("action") or "")
        ]
        response = await save(client, token, removal)
        after = (await client.get(response.headers["location"])).text
        repeated = await save(client, token, removal)

    assert "Your answers to employers" not in before
    assert "1 answer is used again" in profile
    assert "they/them" in page
    assert "The answer is removed." in after
    assert "No answers yet" in after
    assert repeated.status_code == 303


async def test_a_remembered_answer_says_when_the_profile_has_changed_since(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    title = asked("Current job title", field="question_title")
    await ask_in_form(database, job.posting_id, title)
    await prepare(database, ai, job, with_model=False)
    name = field_name(title)
    async with app.signed_in_client() as (client, token):
        await save(client, token, path(job), **{name: "Gardener", f"{name}-everywhere": "yes"})
        before = (await client.get("/profile/answers")).text
        shown = {
            "seen": json.loads(element(before, "page-news").attributes["hx-vals"] or "")["seen"]
        }
        same = await client.get("/profile/answers/news", params=shown)
        await state(Job(title="Head gardener", current=True), database, job)
        news = await client.get("/profile/answers/news", params=shown)
        after = (await client.get("/profile/answers")).text
        profile = (await client.get("/profile")).text

    assert "Your profile has changed since" not in before
    assert "Your profile has changed since" in after
    assert same.status_code == 204
    assert "This page has changed since you opened it." in news.text
    assert "No answers are used again" in profile


async def test_an_open_page_of_remembered_answers_is_told_of_a_new_one(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS)
    name = field_name(PRONOUNS)
    async with app.signed_in_client() as (client, token):
        area = element((await client.get("/profile/answers")).text, "page-news").attributes
        shown = json.loads(area["hx-vals"] or "")
        await save(client, token, path(job), **{name: "they/them", f"{name}-everywhere": "yes"})
        news = await client.get("/profile/answers/news", params=shown)

    assert "sse:applications" in (area["hx-trigger"] or "")
    assert "This page has changed since you opened it." in news.text


async def test_remembered_answers_of_another_account_stay(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS)
    name = field_name(PRONOUNS)
    async with app.signed_in_client() as (client, token):
        await save(client, token, path(job), **{name: "they/them", f"{name}-everywhere": "yes"})
    [kept] = await list_answers_for_all_jobs(job.account_id, today=TODAY, database=database)
    await app.complete_setup(OTHER_PERSON)
    async with app.signed_in_client(OTHER_PERSON) as (client, token):
        page = (await client.get("/profile/answers")).text
        await save(client, token, f"/profile/answers/{kept.given.question_key}/remove")

    assert "they/them" not in page
    assert await list_answers_for_all_jobs(job.account_id, today=TODAY, database=database) == (
        kept,
    )


async def test_an_application_of_an_unknown_job_is_not_found(app: RunningApp) -> None:
    await app.complete_setup()
    async with app.signed_in_client() as (client, _):
        responses = [
            await client.get(f"/applications/{job_id}") for job_id in (UUID(int=1), "x", "list2")
        ]

    assert {one.status_code for one in responses} == {404}


YEARS = asked("Years of experience", "number", field="years")
START = asked("First possible day", "date", field="start")


async def test_a_number_and_a_date_are_entered_and_shown(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, YEARS, START)
    given = {field_name(YEARS): "4.5", field_name(START): "2031-03-31"}
    async with app.signed_in_client() as (client, token):
        empty = (await client.get(path(job))).text
        saved = await save(client, token, path(job), **given)
        filled = (await client.get(path(job))).text

    kinds = {item.attributes.get("name"): item.attributes.get("type") for item in elements(empty)}
    assert (kinds[field_name(YEARS)], kinds[field_name(START)]) == ("text", "date")
    assert saved.status_code == 303
    assert "4.5" in filled
    assert "31 March 2031" in filled


async def test_what_is_no_number_or_date_is_explained(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, YEARS, START)
    async with app.signed_in_client() as (client, token):
        for question, written, message in (
            (YEARS, "about 4", "Enter a number in digits"),
            (START, "31 March", "Enter a date that exists"),
            (START, "2031-02-30", "Enter a date that exists"),
        ):
            refused = await save(client, token, path(job), **{field_name(question): written})

            assert refused.status_code == 422
            assert message in refused.text
            assert f'value="{written}"' in refused.text


async def test_an_answer_that_cannot_count_elsewhere_is_said_to_be_used_only_here(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, NOTICE)
    name = field_name(NOTICE)
    async with app.signed_in_client() as (client, token):
        saved = await save(
            client, token, path(job), **{name: "Free from 1 April", f"{name}-everywhere": "yes"}
        )
        told = (await client.get(saved.headers["location"])).text

    assert saved.headers["location"].endswith("?said=saved_only_here")
    assert "You are asked again for the next application" in told


async def test_own_words_beside_a_choice_are_said_to_be_used_only_here(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, GENDER)
    name = field_name(GENDER)
    entered = {name: "3", f"{name}-beside": "Non-binary", f"{name}-everywhere": "yes"}
    async with app.signed_in_client() as (client, token):
        saved = await save(client, token, path(job), **entered)
        told = (await client.get(saved.headers["location"])).text

    assert "or adds your own words to a choice" in told


async def test_answers_that_were_given_elsewhere_first_are_kept_and_named(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS, NICKNAME, PAY, GENDER)
    mine = {field_name(PRONOUNS): "she/her", field_name(PAY): "20"}
    async with app.signed_in_client() as (client, token):
        await save(client, token, path(job), **{field_name(PRONOUNS): "they/them"})
        mistaken = await save(client, token, path(job), **mine, **{field_name(GENDER): "none"})
        saved = await save(client, token, path(job), **mine)
        told = (await client.get(saved.headers["location"])).text
        same = await save(
            client, token, path(job), **(mine | {field_name(GENDER): "1"}), **{ONLY: GENDER.id}
        )
        every = await save(client, token, path(job), **mine)
        nothing = (await client.get(every.headers["location"])).text

    kept = "“Pronouns” had already been answered, and that answer was kept."
    assert kept in mistaken.text
    assert f"Your answers are saved. {kept}" in told
    assert same.headers["location"].endswith("?said=saved")
    assert "Nothing was saved, because this has been answered in the meantime." in nothing
    assert "open the application under" not in nothing


async def test_nothing_is_said_to_be_done_above_a_form_that_waits_to_be_saved(
    app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS)
    async with app.signed_in_client() as (client, token):
        seen = seen_profile((await client.get(path(job))).text)
        await state(Residence(city="Dallas", country="US"), database, job)
        async with database.unit_of_work() as session:
            await session.execute(
                update(ApplicationRecord).values(state="preparing", next_step_at=func.now())
            )
        preparing = (await client.get(path(job))).text
        refused = await save(
            client, token, path(job), **seen, **{field_name(PRONOUNS): "they/them"}
        )

    assert "There is nothing for you to do" in preparing
    assert 'value="they/them"' in refused.text
    assert "There is nothing for you to do" not in refused.text
