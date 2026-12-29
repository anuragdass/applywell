import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx2
import pytest
from sqlalchemy import func, update

from applywell.config import Settings
from applywell.db import skill_matches
from applywell.db.connection import Database
from applywell.db.models import JobPostingRecord
from applywell.schemas.career import Education, Skill
from applywell.schemas.career import Job as WorkedJob
from applywell.schemas.profile import JobPreferences
from applywell.schemas.resume_facts import PartialDate
from applywell.services import open_jobs
from applywell.services.posting_comparison import compare_read_postings
from applywell.services.profile import add_facts, save_job_preferences, save_user_fact
from applywell.web.job_paths import COMPANIES_PATH
from applywell.web.journey import Journey
from applywell.web.setup_steps import JOB_PREFERENCES
from tests.services.requirement_fit.asking import Asks, was_read
from tests.services.test_open_jobs import Job, add_board, add_job, days_before
from tests.web.conftest import RunningApp
from tests.web.markup import element, elements

PREFERENCES_PATH = Journey.PROFILE.path_of(JOB_PREFERENCES)
HTMX = {"HX-Request": "true"}
OTHER = "other@example.com"
PREFERENCES = JobPreferences(
    roles=("Gardener",), workplaces=frozenset({"onsite"}), open_to_relocation=False
)


async def add_jobs(database: Database, *titles: str) -> list[UUID]:
    board_id = await add_board(database, f"board-{uuid4()}", "Example Orchard")
    return [
        await add_job(
            database, board_id, title, Job(markets=("india",), published=days_before(age))
        )
        for age, title in enumerate(titles)
    ]


async def close(database: Database, job_id: UUID) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            update(JobPostingRecord)
            .where(JobPostingRecord.id == job_id)
            .values(closed_at=days_before(0))
        )


async def decide(
    client: httpx2.AsyncClient,
    token: str,
    job_id: UUID,
    decision: str,
    headers: dict[str, str] | None = None,
) -> httpx2.Response:
    return await client.post(
        f"/jobs/{job_id}/decision",
        data={"decision": decision, "csrf_token": token},
        headers=headers or {},
    )


def titles(page: str) -> list[str]:
    return [part.split("</bdi>")[0] for part in page.split('class="link__label"><bdi>')[1:]]


def paths(page: str) -> list[str]:
    return [
        item.attributes["href"] or ""
        for item in elements(page)
        if item.tag == "a"
        and (item.attributes.get("href") or "").startswith("/jobs")
        and item.attributes["href"] != COMPANIES_PATH
    ]


@pytest.fixture
def pages_of_two(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(open_jobs, "OPEN_JOBS_PAGE_SIZE", 2)


async def test_the_page_lists_the_open_jobs_and_claims_nothing_more(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    await add_jobs(database, "Newest", "Older")
    async with app.signed_in_client() as (client, _):
        response = await client.get("/jobs")

    page = response.text
    assert response.status_code == 200
    assert titles(page) == ["Newest", "Older"]
    assert "2 open jobs" in page
    assert "jobs for you" not in page
    assert "It is sent once you approve it" in page
    assert "Grow things." not in page
    assert "no reasons" not in page
    assert "will apply" not in page
    [current] = [item for item in elements(page) if item.attributes.get("aria-current") == "page"]
    assert current.attributes["href"] == "/jobs"
    assert [item.tag for item in elements(page) if item.tag in {"h1", "h2", "h3"}] == [
        "h1",
        "h2",
        "h3",
        "h3",
        "h2",
        "h2",
    ]


def preferring(role: str, *avoid: str) -> JobPreferences:
    return PREFERENCES.model_copy(update={"roles": (role,), "companies_to_avoid": avoid})


def links(page: str) -> list[str]:
    return [item.attributes.get("href") or "" for item in elements(page) if item.tag == "a"]


async def test_without_preferences_the_page_asks_which_jobs_are_wanted(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    await add_jobs(database, "Gardener")
    async with app.signed_in_client() as (client, _):
        page = (await client.get("/jobs")).text

    assert "All open jobs in your countries, newest first." in page
    assert "Tell Applywell which jobs you want" in page
    assert PREFERENCES_PATH in links(page)
    assert "/jobs?show=all" not in links(page)
    assert titles(page) == ["Gardener"]


async def test_the_page_says_it_shows_the_preferred_roles_and_leads_to_all_jobs_and_back(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    account_id = await app.create_account()
    await save_job_preferences(account_id, preferring("Gardener"), database=database)
    await add_jobs(database, "Gardener", "Baker")
    async with app.signed_in_client() as (client, _):
        matching = (await client.get("/jobs")).text
        every = (await client.get("/jobs?show=all")).text

    assert titles(matching) == ["Gardener"]
    assert "Their title fits one of your preferred roles." in matching
    assert "1 job for you" in matching
    assert "2 open jobs" in every
    assert "for you" not in every
    assert "/jobs?show=all" in links(matching)
    assert titles(every) == ["Gardener", "Baker"]
    assert "whatever the role" in every
    assert "Jobs that fit you" in every
    assert links(every).count("/jobs") >= 2
    for page in (matching, every):
        assert "Change which jobs you want" in page
        assert "does not use your job preferences" not in page
        assert "Companies you asked to avoid" not in page


async def test_when_no_job_fits_the_page_offers_all_jobs_and_the_preferences(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    account_id = await app.create_account()
    await save_job_preferences(
        account_id, preferring("Florist", "Example Forge"), database=database
    )
    await add_jobs(database, "Gardener")
    async with app.signed_in_client() as (client, _):
        page = (await client.get("/jobs")).text

    assert titles(page) == []
    assert "No jobs that fit you are waiting" in page
    assert "Companies you asked to avoid are left out." in page
    assert links(page).count("/jobs?show=all") == 1
    assert links(page).count(PREFERENCES_PATH) == 1


@pytest.mark.usefixtures("pages_of_two")
async def test_the_view_stays_in_the_address_from_page_to_page(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    account_id = await app.create_account()
    await save_job_preferences(account_id, preferring("Florist"), database=database)
    await add_jobs(database, "One", "Two", "Three")
    async with app.signed_in_client() as (client, _):
        first = (await client.get("/jobs?show=all")).text
        [older] = [path for path in links(first) if "cursor=" in path]
        second = (await client.get(older)).text
        damaged = await client.get("/jobs?show=all&cursor=x")
        unknown = await client.get("/jobs?show=everything")

    assert older.startswith("/jobs?show=all&cursor=")
    assert titles(second) == ["Three"]
    assert "Back to the newest jobs" in second
    assert "/jobs?show=all" in links(second)
    assert (damaged.status_code, damaged.headers["location"]) == (303, "/jobs?show=all")
    assert (unknown.status_code, unknown.headers["location"]) == (303, "/jobs")


@pytest.mark.usefixtures("pages_of_two")
async def test_a_person_with_skills_is_told_what_decides_and_what_is_left_out(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    account_id = await app.create_account()
    await save_job_preferences(account_id, preferring("Gardener"), database=database)
    skills = [Skill(name="wound care"), Skill(name="motor controls")]
    await add_facts(account_id, skills, since=None, database=database)
    await save_user_fact(
        account_id,
        WorkedJob(title="Gardener", start=PartialDate(year=2025, month=1), current=True),
        database=database,
    )
    await add_jobs(database, "Gardener", "Gardener", "Gardener")
    board_id = await add_board(database, "far", "Example Forge")
    await add_job(database, board_id, "Gardener", Job(markets=("india",), asks_years=30))
    async with app.signed_in_client() as (client, _):
        first = (await client.get("/jobs")).text
        [more] = [path for path in links(first) if "cursor=" in path]
        second = (await client.get(more)).text

    assert "or they name two or more of your less common skills" in first
    assert "The best fits come first." in first
    assert "1 job left out" in first
    assert "It clearly does not fit your profile" in first
    assert "Jobs that fit your skills are still being looked up." in first
    assert "Show more jobs" in first
    assert "the best 2 of 3" in first
    assert "Back to the best fits" in second
    assert first.count("The title fits a role you prefer: Gardener") == 2
    assert "older" not in first + second


@pytest.mark.usefixtures("pages_of_two")
async def test_without_skills_the_jobs_are_newest_first_and_those_left_out_are_counted(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    account_id = await app.create_account()
    await save_job_preferences(account_id, preferring("Gardener"), database=database)
    await save_user_fact(
        account_id,
        WorkedJob(title="Gardener", start=PartialDate(year=2025, month=1), current=True),
        database=database,
    )
    await add_jobs(database, "Gardener", "Gardener", "Gardener")
    board_id = await add_board(database, "far", "Example Forge")
    for _ in range(2):
        await add_job(database, board_id, "Gardener", Job(markets=("india",), asks_years=30))
    async with app.signed_in_client() as (client, _):
        first = (await client.get("/jobs")).text

    assert "2 jobs left out" in first
    assert "They clearly do not fit your profile or what you want." in first
    assert "the newest 2 of 3" in first
    assert "Show older jobs" in first
    assert "best fits" not in first


async def test_an_empty_list_never_says_nothing_fits_while_the_skills_are_looked_up(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    account_id = await app.create_account()
    skills = [Skill(name="wound care"), Skill(name="motor controls")]
    await add_facts(account_id, skills, since=None, database=database)
    async with app.signed_in_client() as (client, _):
        looking = (await client.get("/jobs")).text
        async with database.unit_of_work() as session:
            claim = await skill_matches.claim_skill_matching(session, account_id, 60)
        assert claim is not None
        async with database.unit_of_work() as session:
            await skill_matches.record_skill_matching_failure(session, claim)
        failed = (await client.get("/jobs")).text

    assert "Jobs that fit your skills are still being looked up" in looking
    assert "No jobs that fit you" not in looking
    assert "did not finish" not in looking
    assert "The search by your skills did not finish" in failed
    assert "still being looked up" not in failed
    assert "No jobs that fit you" not in failed
    for page in (looking, failed):
        assert "/jobs?show=all" in links(page)


async def test_an_empty_list_says_to_look_again_later(app: RunningApp, database: Database) -> None:
    await app.complete_setup()
    async with app.signed_in_client() as (client, _):
        page = (await client.get("/jobs")).text

    assert "No jobs are waiting for your choice" in page
    assert "This page tells you when there are any." in page
    assert paths(page) == ["/jobs"]
    assert f'href="{PREFERENCES_PATH}"' in page


@pytest.mark.usefixtures("pages_of_two")
async def test_first_middle_last_and_emptied_pages_each_say_what_is_so(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    job_ids = await add_jobs(database, "One", "Two", "Three", "Four", "Five")
    async with app.signed_in_client() as (client, token):
        first = (await client.get("/jobs")).text
        [_, older] = paths(first)
        middle = (await client.get(older)).text
        [_, oldest, newest] = paths(middle)
        last = (await client.get(oldest)).text
        await decide(client, token, job_ids[4], "skip")
        emptied = (await client.get(oldest)).text

    assert titles(first) == ["One", "Two"]
    assert "This page shows the newest 2 of 5." in first
    assert "Back to the newest jobs" not in first
    assert titles(middle) == ["Three", "Four"]
    assert "These are older jobs." in middle
    assert "This page shows 2 older jobs of 5." in middle
    assert newest == "/jobs"
    assert titles(last) == ["Five"]
    assert "This page shows 1 older job of 5." in last
    assert "Show older jobs" not in last
    assert titles(emptied) == []
    assert "4 open jobs" in emptied
    assert "No older jobs are left to decide on." in emptied
    assert "Back to the newest jobs" in emptied
    assert "This page shows" not in emptied


@pytest.mark.parametrize("cursor", ["", "x", "%00", "e30=", "a" * 500])
async def test_a_damaged_cursor_leads_to_the_first_page(app: RunningApp, cursor: str) -> None:
    await app.complete_setup()
    async with app.signed_in_client() as (client, _):
        response = await client.get(f"/jobs?cursor={cursor}")

    assert (response.status_code, response.headers["location"]) == (303, "/jobs")


@pytest.mark.parametrize(
    ("decision", "outcome"), [("apply", "Saved: you want to apply"), ("skip", "Skipped")]
)
async def test_a_choice_changes_the_card_and_can_be_undone_with_htmx(
    app: RunningApp, database: Database, decision: str, outcome: str
) -> None:
    await app.complete_setup()
    [job_id] = await add_jobs(database, "Gardener")
    async with app.signed_in_client() as (client, token):
        chosen = await decide(client, token, job_id, decision, HTMX)
        again = await decide(client, token, job_id, decision, HTMX)
        listed = (await client.get("/jobs")).text
        own = (await client.get(f"/jobs/{job_id}")).text
        undone = await decide(client, token, job_id, "undo", HTMX)
        undone_again = await decide(client, token, job_id, "undo", HTMX)

    for response in (chosen, again):
        assert response.status_code == 200
        assert outcome in response.text
        assert 'value="undo"' in response.text
        assert "<html" not in response.text
    assert titles(listed) == []
    assert outcome in own
    for response in (undone, undone_again):
        assert response.status_code == 200
        assert element(response.text, f"job-{job_id}-apply").attributes["value"] == "apply"


async def test_the_page_of_a_job_is_told_when_the_profile_speaks_otherwise_for_it(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    [job_id] = await add_jobs(database, "Gardener")
    async with app.signed_in_client() as (client, token):
        page = (await client.get(f"/jobs/{job_id}")).text
        shown = json.loads(element(page, "page-news").attributes["hx-vals"] or "")
        await decide(client, token, job_id, "apply", HTMX)
        chosen = await client.get(f"/jobs/{job_id}/news", params=shown)
        account_id = await app.create_account()
        await save_job_preferences(account_id, PREFERENCES, database=database)
        news = await client.get(f"/jobs/{job_id}/news", params=shown)
        told = await client.get(f"/jobs/{job_id}/news", params=shown | {"told": "true"})

    assert chosen.status_code == 204
    assert f'href="/jobs/{job_id}"' in news.text
    assert told.status_code == 204


async def test_a_choice_on_the_page_of_the_job_keeps_its_title(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    [job_id] = await add_jobs(database, "Gardener")
    async with app.signed_in_client() as (client, token):
        own = (await client.get(f"/jobs/{job_id}")).text
        chosen = await client.post(
            f"/jobs/{job_id}/decision",
            data={"decision": "skip", "alone": "true", "csrf_token": token},
            headers=HTMX,
        )

    assert 'name="alone" value="true"' in own
    assert "Skipped" in chosen.text
    assert [item.tag for item in elements(chosen.text) if item.tag in {"h1", "h3"}] == ["h1"]


async def test_without_htmx_a_choice_leads_to_the_page_of_the_job(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    [job_id] = await add_jobs(database, "Gardener")
    async with app.signed_in_client() as (client, token):
        chosen = await decide(client, token, job_id, "skip")
        page = (await client.get(chosen.headers["location"])).text
        undone = await decide(client, token, job_id, "undo")
        back = (await client.get("/jobs")).text

    assert (chosen.status_code, chosen.headers["location"]) == (303, f"/jobs/{job_id}")
    assert "Skipped" in page
    assert 'back-link" href="/jobs"' in page
    assert [item.tag for item in elements(page) if item.tag in {"h1", "h2", "h3"}] == ["h1"]
    assert (undone.status_code, undone.headers["location"]) == (303, f"/jobs/{job_id}")
    assert titles(back) == ["Gardener"]


@pytest.mark.parametrize("decision", ["apply", "skip", "undo"])
async def test_a_job_that_closed_meanwhile_is_shown_closed(
    app: RunningApp, database: Database, decision: str
) -> None:
    await app.complete_setup()
    [job_id] = await add_jobs(database, "Gardener")
    await close(database, job_id)
    async with app.signed_in_client() as (client, token):
        response = await decide(client, token, job_id, decision, HTMX)
        own = await client.get(f"/jobs/{job_id}")

    for page in (response, own):
        assert page.status_code == 200
        assert "No longer open" in page.text
        assert f'value="{decision}"' not in page.text


async def test_a_job_that_reopened_after_a_yes_is_to_be_decided_again(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    [job_id] = await add_jobs(database, "Gardener")
    async with app.signed_in_client() as (client, token):
        await decide(client, token, job_id, "apply")
        await close(database, job_id)
        async with database.unit_of_work() as session:
            await session.execute(
                update(JobPostingRecord)
                .where(JobPostingRecord.id == job_id)
                .values(closed_at=None, reopened_at=func.clock_timestamp())
            )
        listed = (await client.get("/jobs")).text
        own = (await client.get(f"/jobs/{job_id}")).text

    assert titles(listed) == ["Gardener"]
    for page in (listed, own):
        assert "Saved: you want to apply" not in page
        assert element(page, f"job-{job_id}-apply").attributes["value"] == "apply"


@pytest.mark.parametrize("job_id", [str(UUID(int=0)), "nonsense", "1"])
async def test_a_job_that_is_not_there_is_not_found(app: RunningApp, job_id: str) -> None:
    await app.complete_setup()
    async with app.signed_in_client() as (client, token):
        form = {"decision": "apply", "csrf_token": token}
        shown = await client.get(f"/jobs/{job_id}")
        plain = await client.post(f"/jobs/{job_id}/decision", data=form)
        swapped = await client.post(f"/jobs/{job_id}/decision", data=form, headers=HTMX)

    for response in (shown, plain, swapped):
        assert response.status_code == 404
        assert "Page not found" in response.text
    assert swapped.headers["hx-retarget"] == "#notices"


@pytest.mark.parametrize(
    "data", [{"decision": "apply"}, {}, {"decision": "later", "csrf_token": ""}]
)
async def test_a_choice_without_its_token_changes_nothing(
    app: RunningApp, database: Database, data: dict[str, str]
) -> None:
    await app.complete_setup()
    [job_id] = await add_jobs(database, "Gardener")
    async with app.signed_in_client() as (client, _):
        response = await client.post(f"/jobs/{job_id}/decision", data=data)
        listed = (await client.get("/jobs")).text

    assert response.status_code == 403
    assert titles(listed) == ["Gardener"]


@pytest.mark.parametrize("data", [{}, {"decision": "later"}])
async def test_a_choice_that_is_not_one_is_refused(
    app: RunningApp, database: Database, data: dict[str, str]
) -> None:
    await app.complete_setup()
    [job_id] = await add_jobs(database, "Gardener")
    async with app.signed_in_client() as (client, token):
        response = await client.post(f"/jobs/{job_id}/decision", data=data | {"csrf_token": token})
        listed = (await client.get("/jobs")).text

    assert response.status_code == 422
    assert titles(listed) == ["Gardener"]


async def test_an_account_without_countries_is_sent_to_the_setup(
    app: RunningApp, database: Database
) -> None:
    [job_id] = await add_jobs(database, "Gardener")
    async with app.signed_in_client() as (client, token):
        listed = await client.get("/jobs")
        own = await client.get(f"/jobs/{job_id}")
        swapped = await decide(client, token, job_id, "skip", HTMX)

    for response in (listed, own):
        assert (response.status_code, response.headers["location"]) == (303, "/setup")
    assert swapped.headers["hx-redirect"] == "/setup"


async def test_one_account_never_sees_the_choices_of_another(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    await app.complete_setup(OTHER)
    [job_id] = await add_jobs(database, "Gardener")
    async with (
        app.signed_in_client() as (client, token),
        app.signed_in_client(OTHER) as (other, _),
    ):
        await decide(client, token, job_id, "skip")
        listed = (await other.get("/jobs")).text
        own = (await other.get(f"/jobs/{job_id}")).text

    assert titles(listed) == ["Gardener"]
    assert "Skipped" not in own


async def test_a_job_whose_place_is_unclear_asks_to_be_checked(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    board_id = await add_board(database, "unclear", "Example Orchard")
    await add_job(database, board_id, "Sure", Job(markets=("india",)))
    unclear = await add_job(database, board_id, "Unsure", Job(markets=(), unplaced=True))
    async with app.signed_in_client() as (client, _):
        listed = (await client.get("/jobs")).text
        own = (await client.get(f"/jobs/{unclear}")).text

    assert listed.count("Check the place:") == 1
    assert "Check the place:" in own


async def test_what_an_employer_writes_is_shown_as_text(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    [job_id] = await add_jobs(database, "<script>alert(1)</script>")
    async with app.signed_in_client() as (client, _):
        listed = (await client.get("/jobs")).text
        own = (await client.get(f"/jobs/{job_id}")).text

    for page in (listed, own):
        assert "<script>alert" not in page
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page


async def test_a_job_in_two_places_is_one_card_that_leads_to_the_other(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    board_id = await add_board(database, "example-orchard", "Example Orchard")
    same_job = uuid4()
    pune, delhi = [
        await add_job(
            database,
            board_id,
            "Gardener",
            Job(markets=("india",), same_job=same_job, places=(place,), published=days_before(age)),
        )
        for age, place in enumerate(("<b>Pune</b>", "Delhi"))
    ]
    async with app.signed_in_client() as (client, token):
        listed = (await client.get("/jobs")).text
        moved = await decide(client, token, delhi, "apply", HTMX)
        other = (await client.get(f"/jobs/{pune}")).text
        skipped = await decide(client, token, pune, "skip", HTMX)

    assert titles(listed) == ["Gardener"]
    assert "Same job in 1 other place" in listed
    assert f"/jobs/{delhi}" in paths(listed)
    assert "You chose this one" not in listed
    assert f'href="/jobs/{pune}"><span><bdi>&lt;b&gt;Pune&lt;/b&gt;</bdi></span></a>' in moved.text
    assert "You chose this one" in other
    assert "Skipped in every place" in skipped.text


async def test_the_reasons_stay_on_the_card_after_a_choice(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    account_id = await app.create_account()
    await save_job_preferences(account_id, preferring("Gardener"), database=database)
    board_id = await add_board(database, "near", "Example Orchard")
    job_id = await add_job(database, board_id, "Gardener", Job(markets=("india",), asks_years=30))
    async with app.signed_in_client() as (client, token):
        listed = (await client.get("/jobs")).text
        decided = (await decide(client, token, job_id, "apply", HTMX)).text

    for page in (listed, decided):
        assert "The title fits a role you prefer: Gardener" in page
        assert "your profile does not show whether you have that" in page
        assert "“<bdi>Years asked.</bdi>”" in page


async def left_out_job(app: RunningApp, database: Database, settings: Settings) -> UUID:
    """A gardener without a master's degree, and a job that demands one."""
    await app.complete_setup()
    account_id = await app.create_account()
    await save_job_preferences(account_id, preferring("Gardener"), database=database)
    await save_user_fact(
        account_id, Education(institution="Hillside College", degree="BSc"), database=database
    )
    [job_id] = await add_jobs(database, "Gardener")
    await was_read(
        database,
        job_id,
        Asks("education", ("Master's degree",), says="A master's degree <b>is</b> required."),
        Asks("skill", ("Espalier & topiary",)),
    )
    await compare_read_postings(
        account_id, today=datetime.now(UTC).date(), database=database, settings=settings
    )
    return job_id


async def test_a_job_left_out_is_found_with_its_reasons(
    app: RunningApp, database: Database, settings: Settings
) -> None:
    await left_out_job(app, database, settings)
    async with app.signed_in_client() as (client, _):
        matching = (await client.get("/jobs")).text
        left_out = (await client.get("/jobs?show=more")).text

    assert titles(matching) == []
    assert "1 job left out" in matching
    assert links(matching).count("/jobs?show=more") == 1
    assert links(matching).count("/jobs?show=all") == 1
    assert links(matching).count(PREFERENCES_PATH) == 1
    assert titles(left_out) == ["Gardener"]
    assert "1 job left out" in left_out
    assert "the education in your profile is below that" in left_out
    assert "A master&#39;s degree &lt;b&gt;is&lt;/b&gt; required." in left_out
    assert "/profile/check/add/skill?name=Espalier+%26+topiary" in links(left_out)
    assert "Jobs that fit you" in left_out
    assert "read in full" not in left_out


async def test_the_list_of_jobs_left_out_can_be_empty(app: RunningApp, database: Database) -> None:
    await app.complete_setup()
    account_id = await app.create_account()
    await save_job_preferences(account_id, preferring("Gardener"), database=database)
    async with app.signed_in_client() as (client, _):
        page = (await client.get("/jobs?show=more")).text

    assert "No jobs are left out" in page
    assert "/jobs" in links(page)


async def test_an_unknown_list_leads_to_the_jobs(app: RunningApp) -> None:
    await app.complete_setup()
    async with app.signed_in_client() as (client, _):
        response = await client.get("/jobs?show=everything")

    assert (response.status_code, response.headers["location"]) == (303, "/jobs")


async def test_a_job_not_read_in_full_says_so_on_the_list_and_on_its_page(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    [open_job, closed] = await add_jobs(database, "Gardener", "Baker")
    async with app.signed_in_client() as (client, token):
        listing = (await client.get("/jobs")).text
        single = (await client.get(f"/jobs/{open_job}")).text
        await close(database, closed)
        gone = (await client.get(f"/jobs/{closed}")).text

    assert "The jobs on this page have not been read in full" in listing
    assert "This job has not been read in full" in single
    assert "read in full" not in gone
    assert token


async def test_a_job_against_a_preference_is_left_out_and_says_why(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    account_id = await app.create_account()
    preferences = preferring("Gardener").model_copy(update={"levels": frozenset({"mid"})})
    await save_job_preferences(account_id, preferences, database=database)
    board = await add_board(database, "example-orchard", "Example Orchard")
    await add_job(database, board, "Lead Gardener", Job(markets=("india",), levels=("lead",)))
    async with app.signed_in_client() as (client, _):
        matching = (await client.get("/jobs")).text
        left_out = (await client.get("/jobs?show=more")).text

    assert titles(matching) == []
    assert "1 job left out" in matching
    assert titles(left_out) == ["Lead Gardener"]
    assert "By its title the level is Lead, and you look for Mid level" in left_out


async def test_the_page_names_the_cities_it_does_not_know(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    account_id = await app.create_account()
    preferences = preferring("Gardener").model_copy(
        update={"cities": ("Austin", "Zzyzx", "Back & Beyond"), "open_to_relocation": False}
    )
    await save_job_preferences(account_id, preferences, database=database)
    async with app.signed_in_client() as (client, _):
        matching = (await client.get("/jobs")).text
        every = (await client.get("/jobs?show=all")).text

    assert "does not know “Zzyzx” or “Back &amp; Beyond”" in matching
    assert "Zzyzx" not in every
