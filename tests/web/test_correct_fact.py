import re
from collections.abc import Awaitable, Callable
from uuid import UUID, uuid4

import httpx2
import pytest

from applywell.db import profile_facts
from applywell.db.connection import Database
from applywell.schemas.career import CAREER_KINDS, Achievement, CareerValue, Job, Link, Skill
from applywell.schemas.career_facts import CareerFacts
from applywell.schemas.check_page import Said
from applywell.schemas.profile import Fact
from applywell.schemas.resume_facts import CheckedResume, Doubt
from applywell.services.career_facts import read_career_facts
from applywell.services.profile import (
    confirm_fact,
    read_facts_including_unconfirmed,
    remove_fact,
)
from applywell.web.career_form import TOO_MANY_POINTS
from applywell.web.check_view import check_page
from applywell.web.check_wording import ALREADY_HAS, GONE, GONE_WHILE_CORRECTING
from applywell.web.routes import correct
from applywell.web.routes.check import is_supported
from tests.db.test_resume_facts import read
from tests.services.checked_resumes import checked, employment, link, position, skill, study
from tests.web.conftest import RunningApp
from tests.web.markup import element, elements
from tests.web.resume_uploads import account_of
from tests.web.test_check_page import OTHER, PATH, a_read_resume, view_of

SAVE_PATH = re.compile(r"/profile/check\?said=corrected&of=([0-9a-f-]+)&at=\1#said")
RESUME = checked(
    experience=(
        employment(
            "Orchard Works",
            position(
                "Head Gardener",
                start=2020,
                highlights=("Pruned the orchard",),
                doubts=(Doubt.LINES_SHARED,),
            ),
        ),
    ),
    education=(study(degree="BSc"),),
    skills=(skill("Pruning"), skill("Grafting")),
    certifications=(),
    links=(link("https://example.com/asha"),),
)


async def facts_of(database: Database, account_id: UUID) -> tuple[Fact, ...]:
    facts = await read_facts_including_unconfirmed(account_id, database=database)
    return tuple(fact for fact in facts if fact.value.kind in CAREER_KINDS)


async def stored(database: Database, account_id: UUID, kind: str) -> Fact:
    return next(fact for fact in await facts_of(database, account_id) if fact.value.kind == kind)


async def skill_named(database: Database, account_id: UUID, name: str) -> Fact:
    return next(
        fact for fact in await facts_of(database, account_id) if fact.value == Skill(name=name)
    )


def correct_path(fact_id: UUID) -> str:
    return f"{PATH}/{fact_id}/correct"


def filled(page: str) -> dict[str, str]:
    """What a browser would send back from the form as it arrived."""
    values: dict[str, str] = {}
    select = ""
    for item in elements(page):
        attributes = item.attributes
        name = attributes.get("name") or ""
        if item.tag == "input" and name:
            if attributes.get("type") != "checkbox" or "checked" in attributes:
                values[name] = attributes.get("value") or ""
        elif item.tag == "select":
            select = name
            values[select] = ""
        elif item.tag == "option" and "selected" in attributes:
            values[select] = attributes.get("value") or ""
    for name, text in re.findall(r'<textarea[^>]*name="(\w+)"[^>]*>\n(.*?)</textarea>', page, re.S):
        values[name] = text
    values.pop("csrf_token", None)
    return values


async def send(
    client: httpx2.AsyncClient, token: str, fact_id: UUID, fields: dict[str, str]
) -> httpx2.Response:
    return await client.post(correct_path(fact_id), data={**fields, "csrf_token": token})


async def open_form(client: httpx2.AsyncClient, fact_id: UUID) -> dict[str, str]:
    response = await client.get(correct_path(fact_id))
    assert response.status_code == 200
    return filled(response.text)


async def test_each_fact_offers_to_be_corrected(app: RunningApp, database: Database) -> None:
    account_id = await a_read_resume(app, database, RESUME)
    facts = await facts_of(database, account_id)
    await confirm_fact(account_id, facts[0].id, database=database)
    async with app.signed_in_client() as (client, _):
        page = (await client.get(PATH)).text

    links = {item.attributes.get("href") for item in elements(page) if item.tag == "a"}
    assert {correct_path(fact.id) for fact in facts} <= links


async def test_a_doubted_achievement_is_corrected_in_a_box_for_long_text(
    app: RunningApp, database: Database
) -> None:
    cut_short = skill("Best Gardener of the", Doubt.MAY_NOT_BE_WHOLE)
    account_id = await a_read_resume(app, database, checked(achievements=(cut_short,)))
    [fact] = await facts_of(database, account_id)
    async with app.signed_in_client() as (client, token):
        page = (await client.get(PATH)).text
        fields = await open_form(client, fact.id)
        whole = {"name": "Best Gardener of the\r\nCounty Fair 2021"}
        response = await send(client, token, fact.id, fields | whole)

    assert "This may be cut short or joined to something else." in page
    assert fields == {"kind": "achievement", "name": "Best Gardener of the"}
    assert response.status_code == 303
    [corrected] = await facts_of(database, account_id)
    assert corrected.value == Achievement(name="Best Gardener of the County Fair 2021")


async def test_with_nothing_left_to_check_a_short_entry_is_removed_on_its_own_page(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database, checked(skills=(skill("Pruning"),)))
    [fact] = await facts_of(database, account_id)
    await confirm_fact(account_id, fact.id, database=database)
    removal = f"{PATH}/{fact.id}/remove"
    async with app.signed_in_client() as (client, token):
        listed = (await client.get(PATH)).text
        own = (await client.get(correct_path(fact.id))).text
        removed = await client.post(removal, data={"csrf_token": token})

    assert f'href="{correct_path(fact.id)}"' in listed
    assert "From your resume" not in listed
    assert removal not in listed
    assert "From your resume" in own
    assert f'action="{removal}"' in own
    assert removed.status_code == 303
    assert await facts_of(database, account_id) == ()


async def test_the_form_holds_what_is_stored(app: RunningApp, database: Database) -> None:
    account_id = await a_read_resume(app, database, RESUME)
    job = await stored(database, account_id, "job")
    async with app.signed_in_client() as (client, _):
        page = (await client.get(correct_path(job.id))).text
        of_link = await open_form(client, (await stored(database, account_id, "link")).id)

    assert filled(page) == {
        "kind": "job",
        "title": "Head Gardener",
        "employer": "Orchard Works",
        "location": "",
        "start_month": "",
        "start_year": "2020",
        "end_month": "",
        "end_year": "",
        "highlights": "Pruned the orchard",
    }
    assert element(page, "form-cancel").attributes["href"] == f"{PATH}#fact-{job.id}"
    assert of_link == {"kind": "link", "link_kind": "other", "url": "https://example.com/asha"}


async def test_a_correction_becomes_the_confirmed_fact_of_the_person(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database, RESUME)
    job = await stored(database, account_id, "job")
    async with app.signed_in_client() as (client, token):
        fields = await open_form(client, job.id)
        response = await send(
            client,
            token,
            job.id,
            fields | {"end_month": "3", "end_year": "2023", "highlights": "Grew apples\r\n"},
        )
        assert response.status_code == 303
        assert SAVE_PATH.fullmatch(response.headers["location"])
        page = (await client.get(response.headers["location"])).text

    saved = await stored(database, account_id, "job")
    assert saved.id != job.id
    assert (saved.source, saved.evidence, saved.doubts) == ("user", None, ())
    assert saved.confirmed_at is not None
    assert isinstance(saved.value, Job)
    assert saved.value.highlights == ("Grew apples",)
    assert saved.value.end is not None
    assert (saved.value.end.year, saved.value.end.month) == (2023, 3)
    said = element(page, "said")
    assert "data-focus" in said.attributes
    assert "Saved and confirmed <bdi>Head Gardener at Orchard Works</bdi>." in page
    assert "Mar 2023" in page
    assert "Pruned the orchard" not in page


async def test_saving_nothing_new_confirms_what_waits_as_it_was_read(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database, RESUME)
    before = await stored(database, account_id, "job")
    async with app.signed_in_client() as (client, token):
        fields = await open_form(client, before.id)
        first = await send(client, token, before.id, fields)
        confirmed = await stored(database, account_id, "job")
        again = await send(client, token, before.id, fields)

    assert first.headers["location"] == again.headers["location"]
    assert confirmed.id == before.id
    assert (confirmed.source, confirmed.evidence) == ("resume", before.evidence)
    assert confirmed.confirmed_at is not None
    assert confirmed.doubts == ()
    assert await stored(database, account_id, "job") == confirmed


async def test_a_second_press_answers_as_the_first_did(app: RunningApp, database: Database) -> None:
    account_id = await a_read_resume(app, database, RESUME)
    pruning = await skill_named(database, account_id, "Pruning")
    async with app.signed_in_client() as (client, token):
        fields = await open_form(client, pruning.id) | {"name": "Fruit pruning"}
        first = await send(client, token, pruning.id, fields)
        again = await send(client, token, pruning.id, fields)
        behind = await client.get(correct_path(pruning.id))

    assert first.status_code == again.status_code == 303
    assert first.headers["location"] == again.headers["location"]
    assert behind.headers["location"] == f"{PATH}?said=gone&of={pruning.id}#said"
    names = [
        fact.value.name
        for fact in await facts_of(database, account_id)
        if isinstance(fact.value, Skill)
    ]
    assert sorted(names) == ["Fruit pruning", "Grafting"]


async def test_what_is_refused_comes_back_as_it_was_typed(
    app: RunningApp, database: Database, caplog: pytest.LogCaptureFixture
) -> None:
    account_id = await a_read_resume(app, database, RESUME)
    job = await stored(database, account_id, "job")
    async with app.signed_in_client() as (client, token):
        fields = await open_form(client, job.id) | {
            "title": "<script>alert(1)</script>",
            "employer": "Secret Employer",
            "start_month": "5",
            "end_year": "2019",
            "current": "yes",
        }
        response = await send(client, token, job.id, fields)

    assert response.status_code == 422
    assert filled(response.text) == fields
    assert "<script>alert" not in response.text
    assert "The end is before the start. Check both dates." in response.text
    assert "Nothing has been saved." in response.text
    assert element(response.text, "end_year").attributes["aria-invalid"] == "true"
    assert "Secret Employer" not in caplog.text
    assert await stored(database, account_id, "job") == job


async def test_what_the_profile_already_has_is_pointed_to(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database, RESUME)
    pruning = await skill_named(database, account_id, "Pruning")
    grafting = await skill_named(database, account_id, "Grafting")
    async with app.signed_in_client() as (client, token):
        fields = await open_form(client, grafting.id) | {"name": "PRUNING"}
        response = await send(client, token, grafting.id, fields)

    assert response.status_code == 422
    assert ALREADY_HAS in response.text
    assert element(response.text, "see-existing").attributes["href"] == f"{PATH}#fact-{pruning.id}"
    assert filled(response.text)["name"] == "PRUNING"
    assert await skill_named(database, account_id, "Grafting") == grafting
    assert await skill_named(database, account_id, "Pruning") == pruning


async def removed(database: Database, account_id: UUID, fact_id: UUID) -> None:
    await remove_fact(account_id, fact_id, database=database)


async def corrected_elsewhere(database: Database, account_id: UUID, fact_id: UUID) -> None:
    correction = Skill(name="Espalier")
    await confirm_fact(account_id, fact_id, correction=correction, database=database)


async def read_again(database: Database, account_id: UUID, _: UUID) -> None:
    await read(database, account_id, checked(skills=(skill("Budding"),)), version=2)


async def resume_removed(database: Database, account_id: UUID, _: UUID) -> None:
    async with database.unit_of_work() as session:
        await profile_facts.discard_unconfirmed_resume_facts(session, account_id)


@pytest.mark.parametrize("meanwhile", [removed, corrected_elsewhere, read_again, resume_removed])
async def test_a_fact_that_changed_elsewhere_is_left_as_it_is(
    app: RunningApp,
    database: Database,
    meanwhile: Callable[[Database, UUID, UUID], Awaitable[None]],
) -> None:
    account_id = await a_read_resume(app, database, RESUME)
    pruning = await skill_named(database, account_id, "Pruning")
    async with app.signed_in_client() as (client, token):
        fields = await open_form(client, pruning.id) | {"name": "Fruit pruning"}
        await meanwhile(database, account_id, pruning.id)
        left = await facts_of(database, account_id)
        response = await send(client, token, pruning.id, fields)

    assert response.status_code == 409
    assert GONE_WHILE_CORRECTING in response.text
    assert filled(response.text) == fields
    buttons = [item for item in elements(response.text) if item.tag == "button"]
    assert [item.attributes.get("type") for item in buttons] == ["submit"]
    assert element(response.text, "form-back").attributes["href"] == PATH
    assert await facts_of(database, account_id) == left


@pytest.mark.parametrize("value", [Skill(name="Espalier"), Job(title="Gardener")])
async def test_a_fact_of_another_account_is_answered_as_one_that_does_not_exist(
    app: RunningApp, database: Database, value: CareerValue
) -> None:
    account_id = await a_read_resume(app, database, RESUME)
    theirs = await skill_named(database, account_id, "Pruning")
    await app.complete_setup(OTHER)
    missing = uuid4()
    async with app.signed_in_client(OTHER) as (client, token):
        fields = (
            {"kind": "skill", "name": "Espalier"}
            if isinstance(value, Skill)
            else {"kind": "job", "title": "Gardener"}
        )
        answers = []
        for fact_id in (theirs.id, missing):
            opened = await client.get(correct_path(fact_id))
            sent = await send(client, token, fact_id, fields)
            answers.append(
                (
                    opened.status_code,
                    opened.headers["location"].replace(str(fact_id), "ID"),
                    sent.status_code,
                    sent.text.replace(str(fact_id), "ID"),
                )
            )

    assert answers[0] == answers[1]
    assert answers[0][2] == 409
    assert await skill_named(database, account_id, "Pruning") == theirs
    assert await facts_of(database, await account_of(app, OTHER)) == ()


async def test_only_work_and_study_are_corrected_here(app: RunningApp, database: Database) -> None:
    account_id = await a_read_resume(app, database, RESUME)
    facts = await read_facts_including_unconfirmed(account_id, database=database)
    basic = next(fact for fact in facts if fact.value.kind == "full_name")
    async with app.signed_in_client() as (client, token):
        opened = await client.get(correct_path(basic.id))
        sent = await send(client, token, basic.id, {"kind": "skill", "name": "Espalier"})
        unknown = await send(client, token, basic.id, {"kind": "full_name", "name": "Mallory"})

    assert opened.headers["location"] == f"{PATH}?said=gone&of={basic.id}#said"
    assert sent.status_code == 409
    assert unknown.status_code == 422
    assert basic in await read_facts_including_unconfirmed(account_id, database=database)


async def test_the_page_needs_a_session_and_a_token(app: RunningApp, database: Database) -> None:
    account_id = await a_read_resume(app, database, RESUME)
    pruning = await skill_named(database, account_id, "Pruning")
    fields = {"kind": "skill", "name": "Espalier"}
    async with app.client() as visitor:
        assert (await visitor.get(correct_path(pruning.id))).headers["location"] == "/login"
        assert (await visitor.post(correct_path(pruning.id), data=fields)).status_code == 303
    async with app.signed_in_client() as (client, _):
        assert (await client.post(correct_path(pruning.id), data=fields)).status_code == 403

    assert await skill_named(database, account_id, "Pruning") == pruning


async def test_a_job_that_holds_a_whole_resume_is_saved(
    app: RunningApp, database: Database
) -> None:
    points = tuple("क" * 2000 for _ in range(20))
    resume: CheckedResume = checked(
        experience=(employment("Orchard Works", position(highlights=points)),)
    )
    account_id = await a_read_resume(app, database, resume)
    job = (await view_of(database, account_id)).jobs[0]
    async with app.signed_in_client() as (client, token):
        fields = await open_form(client, job.id) | {"title": "Grower"}
        response = await send(client, token, job.id, fields)
        too_much = await send(client, token, job.id, fields | {"highlights": "क" * 60_000})

    assert response.status_code == 303
    assert too_much.status_code == 413
    saved = (await view_of(database, account_id)).jobs[0].value
    assert isinstance(saved, Job)
    assert (saved.title, saved.highlights) == ("Grower", points)


@pytest.mark.parametrize("kind", ["skill", "job"])
async def test_an_address_cannot_claim_a_correction_that_is_not_there(
    app: RunningApp, database: Database, kind: str
) -> None:
    account_id = await a_read_resume(app, database, RESUME)
    waiting = await stored(database, account_id, kind)
    async with app.signed_in_client() as (client, _):
        page = (await client.get(f"{PATH}?said=corrected&of={waiting.id}")).text
        gone = (await client.get(f"{PATH}?said=gone&of={uuid4()}")).text

    assert "Saved and confirmed" not in page
    assert GONE in gone
    assert not is_supported(
        Said.CORRECTED, uuid4(), check_page(await view_of(database, account_id))
    )


async def test_a_body_full_of_refused_lines_is_answered_in_one_sentence(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database, RESUME)
    job = await stored(database, account_id, "job")
    lines = "-\n" * 120_000
    async with app.signed_in_client() as (client, token):
        fields = await open_form(client, job.id) | {"highlights": lines}
        response = await send(client, token, job.id, fields)

    assert response.status_code == 422
    assert response.text.count(TOO_MANY_POINTS) == 2
    assert len(response.text) < len(lines) + 20_000
    assert await stored(database, account_id, "job") == job


async def test_a_fact_that_goes_between_the_read_and_the_write_is_not_brought_back(
    app: RunningApp, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    account_id = await a_read_resume(app, database, RESUME)
    pruning = await skill_named(database, account_id, "Pruning")

    async def read_then_lose(account: UUID, *, database: Database) -> CareerFacts:
        facts = await read_career_facts(account, database=database)
        if facts.value_of(pruning.id):
            await remove_fact(account, pruning.id, database=database)
        return facts

    async with app.signed_in_client() as (client, token):
        fields = await open_form(client, pruning.id) | {"name": "Fruit pruning"}
        monkeypatch.setattr(correct, "read_career_facts", read_then_lose)
        response = await send(client, token, pruning.id, fields)

    assert response.status_code == 409
    assert filled(response.text) == fields
    assert [
        fact.value for fact in await facts_of(database, account_id) if fact.id == pruning.id
    ] == []


async def test_a_value_that_only_a_new_reading_offers_does_not_count_as_saved(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database, RESUME)
    pruning = await skill_named(database, account_id, "Pruning")
    async with app.signed_in_client() as (client, token):
        fields = await open_form(client, pruning.id) | {"name": "Fruit pruning"}
        await read(database, account_id, checked(skills=(skill("Fruit pruning"),)), version=2)
        response = await send(client, token, pruning.id, fields)

    assert response.status_code == 409
    offered = await skill_named(database, account_id, "Fruit pruning")
    assert offered.confirmed_at is None


async def test_a_kind_that_is_not_the_facts_own_changes_nothing(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database, RESUME)
    pruning = await skill_named(database, account_id, "Pruning")
    async with app.signed_in_client() as (client, token):
        response = await send(client, token, pruning.id, {"kind": "job", "title": "Gardener"})

    assert response.status_code == 409
    assert await skill_named(database, account_id, "Pruning") == pruning


async def test_a_repeated_address_is_said_at_the_address(
    app: RunningApp, database: Database
) -> None:
    resume = checked(links=(link("https://example.com/a"), link("https://example.com/b")))
    account_id = await a_read_resume(app, database, resume)
    second = next(
        fact
        for fact in await facts_of(database, account_id)
        if isinstance(fact.value, Link) and fact.value.url.endswith("/b")
    )
    async with app.signed_in_client() as (client, token):
        fields = await open_form(client, second.id) | {"url": "https://example.com/a"}
        response = await send(client, token, second.id, fields)

    assert response.status_code == 422
    assert element(response.text, "url").attributes["aria-invalid"] == "true"
    assert element(response.text, "url-error")


async def test_what_is_both_gone_and_wrong_is_said_to_be_gone(
    app: RunningApp, database: Database
) -> None:
    account_id = await a_read_resume(app, database, RESUME)
    pruning = await skill_named(database, account_id, "Pruning")
    async with app.signed_in_client() as (client, token):
        fields = await open_form(client, pruning.id) | {"name": ""}
        await remove_fact(account_id, pruning.id, database=database)
        response = await send(client, token, pruning.id, fields)

    assert response.status_code == 409
    assert GONE_WHILE_CORRECTING in response.text
