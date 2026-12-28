import asyncio
from collections.abc import Iterable
from uuid import UUID, uuid4

import httpx2
import pytest
from sqlalchemy import text

from applywell.db import profile_facts, resumes
from applywell.db.connection import Database
from applywell.db.profile_facts import FactNotFoundError
from applywell.schemas.career import CAREER_KINDS, Skill
from applywell.schemas.career_facts import CareerFacts
from applywell.schemas.check_page import Said
from applywell.schemas.profile import Fact, ProposedFact
from applywell.schemas.resume_facts import CheckedResume, Doubt, UnusedLines
from applywell.schemas.stored_resumes import ReadingFailure
from applywell.services.career_facts import read_career_facts
from applywell.services.profile import (
    read_confirmed_facts,
    read_facts_including_unconfirmed,
    remove_fact,
)
from applywell.web.check_view import digest_of
from applywell.web.check_wording import (
    ALSO_CHANGED,
    BEING_READ,
    CHANGED,
    GONE,
    REPEATED,
    said_sentence,
)
from tests.conftest import eventually
from tests.db.test_resume_facts import claim, read, upload
from tests.proposed_facts import propose_facts
from tests.services.checked_resumes import checked, employment, position, skill
from tests.web.conftest import RunningApp
from tests.web.markup import element, elements
from tests.web.resume_uploads import account_of

PATH = "/profile/check"
NEWS = f"{PATH}/news"
HTMX = {"HX-Request": "true"}
OTHER = "other@example.com"
RESUME = checked(
    experience=(
        employment(
            "Orchard Works",
            position("Head Gardener", start=2020),
            position(doubts=(Doubt.LINES_SHARED,)),
        ),
    ),
    skills=(skill("Pruning"), skill("Grafting"), skill("Skills", Doubt.MAY_BE_A_LABEL)),
)


async def a_read_resume(
    app: RunningApp, database: Database, resume: CheckedResume = RESUME, version: int = 1
) -> UUID:
    await app.complete_setup()
    account_id = await account_of(app)
    await read(database, account_id, resume, version)
    return account_id


async def confirmed_of(database: Database, account_id: UUID) -> list[UUID]:
    """What is confirmed of work and study, leaving out what Basics asked."""
    confirmed = await read_confirmed_facts(account_id, database=database)
    return [fact.id for fact in confirmed if fact.value.kind in CAREER_KINDS]


async def view_of(database: Database, account_id: UUID) -> CareerFacts:
    return await read_career_facts(account_id, database=database)


def every(view: CareerFacts) -> tuple[Fact, ...]:
    return (*view.jobs, *view.skills)


def by_name(view: CareerFacts, name: str) -> Fact:
    return next(fact for fact in view.skills if fact.value == Skill(name=name))


def inputs(page: str, name: str) -> list[str]:
    return [
        item.attributes.get("value") or ""
        for item in elements(page)
        if item.tag == "input" and item.attributes.get("name") == name
    ]


def forms(page: str) -> list[str]:
    return [item.attributes.get("action") or "" for item in elements(page) if item.tag == "form"]


def confirmed_states(page: str) -> int:
    return page.count("fact__state--confirmed")


async def post(
    client: httpx2.AsyncClient,
    token: str,
    path: str,
    *,
    htmx: bool = False,
    **fields: str,
) -> httpx2.Response:
    return await client.post(
        path, data={"csrf_token": token, **fields}, headers=HTMX if htmx else {}
    )


async def press_confirm_all(
    client: httpx2.AsyncClient, token: str, page: str, *, htmx: bool = False
) -> httpx2.Response:
    [shown] = inputs(page, "shown")
    return await post(client, token, f"{PATH}/confirm", htmx=htmx, shown=shown)


async def test_the_page_needs_a_session_and_a_token(app: RunningApp, database: Database) -> None:
    account_id = await a_read_resume(app, database)
    [target, *_] = every(await view_of(database, account_id))
    async with app.client() as visitor:
        for path in (PATH, NEWS):
            assert (await visitor.get(path)).headers["location"] == "/login"
        assert (await visitor.post(f"{PATH}/confirm")).headers["location"] == "/login"
    async with app.signed_in_client() as (client, _):
        for path in (
            f"{PATH}/confirm",
            f"{PATH}/{target.id}/confirm",
            f"{PATH}/{target.id}/remove",
        ):
            assert (await client.post(path, data={"shown": ""})).status_code == 403
            assert (await client.get(path)).status_code in (404, 405)
    assert await confirmed_of(database, account_id) == []


async def test_what_waits_is_listed_with_the_doubtful_first(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database)
    async with app.signed_in_client() as (client, _):
        page = (await client.get(PATH)).text

    assert "5 things wait for you" in page
    assert "2 still need a closer look. They come first below." in page
    assert "Confirm the 3 clear ones" in page
    assert page.index("Look at these first") < page.index(">Jobs</h2>")
    assert page.count("From your resume") == 5
    assert "Skills: Pruning" in page
    opened = [
        item for item in elements(page) if item.tag == "details" and "open" in item.attributes
    ]
    assert len(opened) == 2
    assert confirmed_states(page) == 0
    assert len(inputs(page, "shown")) == 1
    assert len(inputs(page, "shown")[0]) == 64
    assert str(account_id) not in page


async def test_everything_certain_is_confirmed_with_one_press(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database)
    async with app.signed_in_client() as (client, token):
        response = await press_confirm_all(client, token, (await client.get(PATH)).text)
        assert response.status_code == 303
        assert response.headers["location"] == f"{PATH}?said=confirmed_at_once#said"
        page = (await client.get(response.headers["location"])).text

    assert "The clear ones are confirmed. 2 still need a closer look." in page
    assert "Confirm the" not in page
    assert confirmed_states(page) == 3
    assert len(await confirmed_of(database, account_id)) == 3


async def test_a_reading_that_finished_meanwhile_confirms_nothing(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database)
    async with app.signed_in_client() as (client, token):
        seen = (await client.get(PATH)).text
        await read(database, account_id, checked(skills=(skill("Budding"),)), version=2)
        response = await press_confirm_all(client, token, seen, htmx=True)

    assert response.status_code == 200
    assert response.headers["HX-Retarget"] == "#check"
    assert said_sentence(Said.CHANGED_SO_NOTHING) in response.text
    assert "Budding" in response.text
    assert await confirmed_of(database, account_id) == []


async def test_a_second_press_says_there_was_nothing_left(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database)
    async with app.signed_in_client() as (client, token):
        seen = (await client.get(PATH)).text
        await press_confirm_all(client, token, seen, htmx=True)
        again = await press_confirm_all(client, token, seen, htmx=True)

    assert said_sentence(Said.NOTHING_AT_ONCE) in again.text
    assert len(await confirmed_of(database, account_id)) == 3


async def test_one_doubtful_fact_is_confirmed_by_itself(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database)
    view = await view_of(database, account_id)
    doubted = by_name(view, "Skills")
    async with app.signed_in_client() as (client, token):
        page = (await client.get(PATH)).text
        [seen] = inputs(page, "seen")
        answer = await post(
            client, token, f"{PATH}/{doubted.id}/confirm", htmx=True, seen=seen, state="read"
        )

    assert "HX-Retarget" not in answer.headers
    assert element(answer.text, f"fact-{doubted.id}").tag == "li"
    assert "data-focus" in element(answer.text, f"fact-{doubted.id}-state").attributes
    assert "autofocus" not in answer.text
    assert element(answer.text, "check-summary").attributes["hx-swap-oob"] == "true"
    assert "4 things wait for you" in answer.text
    assert "Skills: confirmed." in answer.text
    assert f"{PATH}/{doubted.id}/confirm" not in forms(answer.text)
    assert await confirmed_of(database, account_id) == [doubted.id]


async def test_a_press_on_a_list_that_changed_redraws_it(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database)
    target = by_name(await view_of(database, account_id), "Pruning")
    async with app.signed_in_client() as (client, token):
        [seen] = inputs((await client.get(PATH)).text, "seen")
        await propose_facts(
            account_id,
            [ProposedFact(value=Skill(name="Budding"), evidence="Budding")],
            database=database,
        )
        confirmed = await post(client, token, f"{PATH}/{target.id}/confirm", htmx=True, seen=seen)
        removed = await post(client, token, f"{PATH}/{target.id}/remove", htmx=True, seen=seen)

    for answer, outcome in ((confirmed, "Confirmed"), (removed, "Removed")):
        assert answer.headers["HX-Retarget"] == "#check"
        assert answer.text.index(f"{outcome} <bdi>Pruning</bdi>.") < answer.text.index(ALSO_CHANGED)
        assert "Budding" in answer.text


async def test_a_removed_fact_leaves_a_line_that_says_so(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database)
    view = await view_of(database, account_id)
    target = by_name(view, "Grafting")
    async with app.signed_in_client() as (client, token):
        [seen] = inputs((await client.get(PATH)).text, "seen")
        first = await post(client, token, f"{PATH}/{target.id}/remove", htmx=True, seen=seen)
        again = await post(client, token, f"{PATH}/{target.id}/remove", htmx=True, seen=seen)

    assert "HX-Retarget" not in first.headers
    assert "Removed <bdi>Grafting</bdi>. A later reading of your resume can offer it again." in (
        first.text
    )
    assert "4 things wait for you" in first.text
    remaining = [fact.id for fact in every(await view_of(database, account_id))]
    assert inputs(first.text, "seen") == [digest_of(remaining)]
    assert GONE in again.text
    assert again.headers["HX-Retarget"] == "#check"


async def test_a_confirmed_fact_can_be_removed_and_the_page_says_where(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database)
    async with app.signed_in_client() as (client, token):
        await press_confirm_all(client, token, (await client.get(PATH)).text)
        view = await view_of(database, account_id)
        wrong, kept = by_name(view, "Pruning"), by_name(view, "Grafting")
        response = await post(client, token, f"{PATH}/{wrong.id}/remove")
        page = (await client.get(response.headers["location"])).text

    assert response.headers["location"] == f"{PATH}?said=removed&of={wrong.id}&at={kept.id}#said"
    assert page.index('id="said"') < page.index(f'id="fact-{kept.id}"')
    assert "Pruning" not in page
    assert "The one you removed is no longer in your profile." in page
    confirmed = await confirmed_of(database, account_id)
    assert wrong.id not in confirmed
    assert len(confirmed) == confirmed_states(page) == 2


async def test_without_scripts_a_confirmation_comes_back_to_where_the_person_was(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database)
    view = await view_of(database, account_id)
    certain, doubtful_job, label = (
        by_name(view, "Pruning"),
        view.jobs[1],
        by_name(view, "Skills"),
    )
    async with app.signed_in_client() as (client, token):
        stays = await post(client, token, f"{PATH}/{certain.id}/confirm")
        moves = await post(client, token, f"{PATH}/{doubtful_job.id}/confirm")

    assert stays.headers["location"] == (
        f"{PATH}?said=confirmed&of={certain.id}&at={certain.id}#said"
    )
    assert moves.headers["location"] == (
        f"{PATH}?said=confirmed&of={doubtful_job.id}&at={label.id}#said"
    )
    async with app.signed_in_client() as (client, _):
        page = (await client.get(moves.headers["location"])).text
    assert "Confirmed <bdi>Gardener at Orchard Works</bdi>." in page


async def test_a_repeat_is_said_at_the_fact_and_nothing_is_confirmed(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database)
    target = by_name(await view_of(database, account_id), "Pruning")
    async with app.signed_in_client() as (client, token):
        await propose_facts(
            account_id,
            [ProposedFact(value=Skill(name="pruning"), evidence="pruning")],
            database=database,
        )
        [seen] = inputs((await client.get(PATH)).text, "seen")
        answer = await post(client, token, f"{PATH}/{target.id}/confirm", htmx=True, seen=seen)
        plain = await post(client, token, f"{PATH}/{target.id}/confirm")
        page = (await client.get(plain.headers["location"])).text

    assert answer.status_code == 200
    assert "HX-Retarget" not in answer.headers
    assert REPEATED in answer.text
    assert "data-focus" in element(answer.text, f"fact-{target.id}-problem").attributes
    assert REPEATED in page
    assert await confirmed_of(database, account_id) == []


async def test_a_fact_that_is_gone_gives_a_sentence_and_the_present_list(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database)
    target = by_name(await view_of(database, account_id), "Pruning")
    async with app.signed_in_client() as (client, token):
        await remove_fact(account_id, target.id, database=database)
        for action in ("confirm", "remove"):
            response = await post(client, token, f"{PATH}/{target.id}/{action}")
            assert response.headers["location"] == f"{PATH}?said=gone&of={target.id}#said"
        page = (await client.get(response.headers["location"])).text
        unknown = await post(client, token, f"{PATH}/{uuid4()}/confirm", htmx=True)
        malformed = await post(client, token, f"{PATH}/not-an-id/confirm")

    assert GONE in page
    assert GONE in unknown.text
    assert malformed.status_code == 422


async def test_only_work_and_study_can_be_changed_here(app: RunningApp, database: Database) -> None:
    account_id = await a_read_resume(app, database)
    stored = await read_facts_including_unconfirmed(account_id, database=database)
    name = next(fact for fact in stored if fact.value.kind == "full_name")
    async with app.signed_in_client() as (client, token):
        response = await post(client, token, f"{PATH}/{name.id}/remove")

    assert response.headers["location"] == f"{PATH}?said=gone&of={name.id}#said"
    assert name in await read_facts_including_unconfirmed(account_id, database=database)


async def test_one_account_never_sees_or_changes_the_facts_of_another(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database)
    before = await view_of(database, account_id)
    target = by_name(before, "Pruning")
    async with (
        app.signed_in_client() as (mine, _),
        app.signed_in_client(OTHER) as (other, token),
    ):
        [shown] = inputs((await mine.get(PATH)).text, "shown")
        page = (await other.get(PATH)).text
        await post(other, token, f"{PATH}/confirm", shown=shown)
        await post(other, token, f"{PATH}/{target.id}/confirm", htmx=True)
        await post(other, token, f"{PATH}/{target.id}/remove", htmx=True)

    assert "Pruning" not in page
    assert "There is nothing to check yet" in page
    assert await view_of(database, account_id) == before
    with pytest.raises(FactNotFoundError):
        await remove_fact(await account_of(app, OTHER), target.id, database=database)


def links(page: str) -> Iterable[str]:
    return [item.attributes.get("href") or "" for item in elements(page) if item.tag == "a"]


async def test_each_state_without_facts_says_what_to_do(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    account_id = await account_of(app)
    async with app.signed_in_client() as (client, _):
        nothing = (await client.get(PATH)).text
        await upload(database, account_id)
        waiting = (await client.get(PATH)).text
        await read(database, account_id, checked(), version=2)
        read_empty = (await client.get(PATH)).text

    assert "There is nothing to check yet" in nothing
    assert "/profile/resume" in links(nothing)
    assert "Waiting to be read." in waiting
    assert "This page updates by itself." in waiting
    assert "your resume has to be read again" in read_empty
    assert "/profile/resume" in links(read_empty)


async def test_when_all_is_confirmed_the_page_leads_to_the_jobs(
    app: RunningApp, database: Database
) -> None:
    await a_read_resume(app, database, checked(skills=(skill("Pruning"),)))
    async with app.signed_in_client() as (client, token):
        await press_confirm_all(client, token, (await client.get(PATH)).text)
        page = (await client.get(PATH)).text

    assert "Everything here is confirmed" in page
    assert "/jobs" in links(page)


async def test_the_resume_step_and_the_overview_ask_for_a_check_only_while_something_waits(
    app: RunningApp, database: Database
) -> None:
    await a_read_resume(app, database, checked(skills=(skill("Pruning"),)))
    async with app.signed_in_client() as (client, token):
        resume = (await client.get("/setup/resume")).text
        overview = (await client.get("/")).text
        await press_confirm_all(client, token, (await client.get(PATH)).text)
        resume_after = (await client.get("/setup/resume")).text
        overview_after = (await client.get("/")).text

    assert PATH in links(resume)
    assert element(resume, "resume-continue").attributes["class"] == "button button--secondary"
    assert PATH in links(overview)
    assert "1 thing waits for you to check" in overview
    assert element(resume_after, "resume-continue").attributes["class"] == "button button--primary"
    assert element(resume_after, "resume-profile").attributes["class"] == "button button--quiet"
    assert "Check what was read" not in resume_after
    assert PATH in links(overview_after)
    assert "for you to check" not in overview_after


async def news(client: httpx2.AsyncClient, page: str, told: str = "") -> httpx2.Response:
    [seen], [state] = inputs(page, "seen"), inputs(page, "state")
    return await client.get(NEWS, params={"seen": seen, "state": state, "told": told})


async def test_a_new_reading_is_announced_without_moving_the_list(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database)
    async with app.signed_in_client() as (client, _):
        page = (await client.get(PATH)).text
        quiet = await news(client, page)
        await upload(database, account_id, version=2)
        being_read = await news(client, page)
        await read(database, account_id, checked(skills=(skill("Budding"),)), version=2)
        arrived = await news(client, page)
        [told] = inputs(arrived.text, "told")
        repeated = await news(client, page, told)

    assert quiet.status_code == repeated.status_code == 204
    assert "Your resume is being read." in being_read.text
    assert CHANGED in arrived.text
    assert PATH in links(arrived.text)
    assert "HX-Retarget" not in arrived.headers
    assert "Budding" not in arrived.text


async def test_the_first_facts_are_shown_directly(app: RunningApp, database: Database) -> None:
    await app.complete_setup()
    account_id = await account_of(app)
    await upload(database, account_id)
    async with app.signed_in_client() as (client, _):
        page = (await client.get(PATH)).text
        await read(database, account_id, RESUME)
        arrived = await news(client, page)

    assert arrived.headers["HX-Retarget"] == "#check"
    assert "Pruning" in arrived.text
    assert "5 things wait for you" in arrived.text


async def test_text_from_a_resume_is_only_ever_text(app: RunningApp, database: Database) -> None:
    hostile = checked(skills=(skill('<img src=x onerror="alert(1)">'),))
    await a_read_resume(app, database, hostile)
    async with app.signed_in_client() as (client, _):
        page = (await client.get(PATH)).text

    assert "<img src=x" not in page
    assert "&lt;img src=x" in page


@pytest.mark.parametrize(
    "query",
    [
        "said=confirmed_at_once",
        "said=nothing_at_once",
        "said=confirmed",
        "said=confirmed&of={waiting}",
        "said=removed",
        "said=removed&of={waiting}",
        "said=gone&of={waiting}",
        "said=repeated&of={unknown}",
    ],
)
async def test_an_address_cannot_make_the_page_say_what_is_not_so(
    app: RunningApp, database: Database, query: str
) -> None:
    account_id = await a_read_resume(app, database)
    waiting = by_name(await view_of(database, account_id), "Pruning").id
    async with app.signed_in_client() as (client, _):
        page = (await client.get(f"{PATH}?{query.format(waiting=waiting, unknown=uuid4())}")).text

    assert 'id="said"' not in page


async def test_removing_the_only_fact_says_what_a_reload_says(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database, checked(skills=(skill("Pruning"),)))
    [only] = (await view_of(database, account_id)).skills
    async with app.signed_in_client() as (client, token):
        [seen] = inputs((await client.get(PATH)).text, "seen")
        answer = await post(client, token, f"{PATH}/{only.id}/remove", htmx=True, seen=seen)
        reloaded = (await client.get(PATH)).text

    empty = "No jobs, education or skills are listed here"
    assert answer.headers["HX-Retarget"] == "#check"
    assert empty in answer.text
    assert empty in reloaded
    assert "Removed <bdi>Pruning</bdi>." in answer.text
    assert "Everything here is confirmed" not in answer.text
    assert ALSO_CHANGED not in answer.text


async def test_the_last_confirmation_is_read_out_as_the_summary_words_it(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database, checked(skills=(skill("Pruning"),)))
    [only] = (await view_of(database, account_id)).skills
    async with app.signed_in_client() as (client, token):
        [seen] = inputs((await client.get(PATH)).text, "seen")
        answer = await post(client, token, f"{PATH}/{only.id}/confirm", htmx=True, seen=seen)

    assert "Pruning: confirmed. Everything here is confirmed." in answer.text
    assert "0 things" not in answer.text


async def the_server_waits_for_a_lock(database: Database) -> bool:
    async with database.unit_of_work() as session:
        waiting = await session.scalar(
            text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )
        )
    return bool(waiting)


async def test_confirming_all_confirms_nothing_if_one_is_removed_meanwhile(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database)
    target = by_name(await view_of(database, account_id), "Pruning")
    async with app.signed_in_client() as (client, token):
        page = (await client.get(PATH)).text
        async with database.unit_of_work() as session:
            await profile_facts.delete_fact(session, account_id, target.id)
            pressing = asyncio.create_task(press_confirm_all(client, token, page, htmx=True))
            await eventually(lambda: the_server_waits_for_a_lock(database))
        answer = await pressing

    assert said_sentence(Said.CHANGED_SO_NOTHING) in answer.text
    assert await confirmed_of(database, account_id) == []


async def fail_the_reading(database: Database, resume_id: UUID) -> None:
    held = await claim(database, resume_id)
    async with database.unit_of_work() as session:
        await resumes.fail_resume_reading(session, held, ReadingFailure.NO_FACTS_FOUND)


def notices(answer: str) -> int:
    return sum(
        1 for item in elements(answer) if "notice" in (item.attributes.get("class") or "").split()
    )


async def test_a_failed_reading_without_earlier_facts_says_so_and_leads_to_the_resume(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    account_id = await account_of(app)
    resume_id = await upload(database, account_id)
    async with app.signed_in_client() as (client, _):
        waiting = (await client.get(PATH)).text
        await fail_the_reading(database, resume_id)
        live = await news(client, waiting)
        page = (await client.get(PATH)).text

    for answer in (live.text, page):
        assert "Nothing could be read" in answer
        assert "could not read it." in answer
        assert "/profile/resume" in links(answer)
    assert live.headers["HX-Retarget"] == "#check"


async def test_one_notice_follows_every_state_of_a_reading_beside_earlier_facts(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database)
    async with app.signed_in_client() as (client, token):
        await press_confirm_all(client, token, (await client.get(PATH)).text)
        page = (await client.get(PATH)).text
        told = ""

        async def follow() -> str:
            nonlocal told
            answer = await news(client, page, told)
            assert answer.status_code == 200
            [told] = inputs(answer.text, "told")
            return answer.text

        await fail_the_reading(database, await upload(database, account_id, version=2))
        failed = await follow()
        reloaded = (await client.get(PATH)).text
        resume_id = await upload(database, account_id, version=3)
        waiting = await follow()
        held = await claim(database, resume_id)
        being_read = await follow()
        async with database.unit_of_work() as session:
            await resumes.fail_resume_reading(session, held, ReadingFailure.NO_FACTS_FOUND)
        failed_again = await follow()

    assert reloaded.count("could not read it.") == 1
    assert BEING_READ not in reloaded
    for answer in (failed, failed_again):
        assert notices(answer) == 1
        assert "could not read it." in answer
        assert "/profile/resume" in links(answer)
        assert BEING_READ not in answer
    for answer in (waiting, being_read):
        assert notices(answer) == 1
        assert BEING_READ in answer
        assert "could not read it." not in answer


async def test_the_notice_goes_when_a_reading_ends_with_nothing_new(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database, checked(skills=(skill("Pruning"),)))
    async with app.signed_in_client() as (client, token):
        await press_confirm_all(client, token, (await client.get(PATH)).text)
        page = (await client.get(PATH)).text
        await upload(database, account_id, version=2)
        during = await news(client, page)
        [told] = inputs(during.text, "told")
        await read(database, account_id, checked(skills=(skill("Pruning"),)), version=2)
        after = await news(client, page, told)

    assert BEING_READ in during.text
    assert after.status_code == 200
    assert notices(after.text) == 0


async def test_lines_of_the_resume_that_no_fact_uses_are_shown_as_text(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    account_id = await account_of(app)
    unused = (UnusedLines(heading=1, numbers=(2, 3)),)
    text = "EXPERIENCE\nCook at <b>Blue Door</b>\n2015 - 2016"
    resume = RESUME.model_copy(update={"unused_lines": unused})
    await read(database, account_id, resume, text=text)

    async with app.signed_in_client() as (client, _):
        page = (await client.get(PATH)).text

    assert "2 lines of your resume are not used here." in page
    assert 'href="#unused"' in page
    assert element(page, "unused").tag == "section"
    assert "<bdi>EXPERIENCE</bdi>" in page
    assert "Cook at &lt;b&gt;Blue Door&lt;/b&gt;" in page


async def test_nothing_is_said_of_unused_lines_when_every_line_is_used(
    app: RunningApp, database: Database
) -> None:
    await a_read_resume(app, database)

    async with app.signed_in_client() as (client, _):
        page = (await client.get(PATH)).text

    assert "unused" not in page
