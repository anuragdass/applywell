from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import get_args
from uuid import UUID, uuid4

import httpx2
import pytest
from sqlalchemy import select

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.models import JobBoardRecord
from applywell.schemas.added_companies import AddedCompany
from applywell.schemas.jobs import FeedFailure
from applywell.services import added_companies
from applywell.services.added_companies import read_watched_companies
from applywell.services.starter_companies import starter_companies
from applywell.web.company_wording import SAID, CompanySaid, company_card
from tests.job_feeds import greenhouse_job
from tests.services.test_job_boards import feed, refresh
from tests.web.conftest import RunningApp, running_app
from tests.web.markup import element, elements
from tests.web.test_live_updates import event_stream, next_event

PATH = "/jobs/companies"
OTHER_PERSON = "other@example.com"
LINK = "https://job-boards.greenhouse.io/example-orchard"
NAME = "Example Orchard"
CHECKED = datetime(2026, 3, 1, 12, tzinfo=UTC)


@pytest.fixture
async def account(app: RunningApp) -> UUID:
    await app.complete_setup()
    return await app.create_account()


async def post(client: httpx2.AsyncClient, token: str, link: str, name: str) -> httpx2.Response:
    return await client.post(PATH, data={"csrf_token": token, "link": link, "company": name})


async def board_ids(database: Database) -> list[UUID]:
    async with database.unit_of_work() as session:
        return list(await session.scalars(select(JobBoardRecord.id)))


async def names(database: Database, settings: Settings, account_id: UUID) -> list[str]:
    watched = await read_watched_companies(account_id, database=database, settings=settings)
    return [company.company for company in watched.added]


async def test_the_jobs_page_leads_to_the_companies(app: RunningApp, account: UUID) -> None:
    async with app.signed_in_client() as (client, _):
        jobs = (await client.get("/jobs")).text
        page = (await client.get(PATH)).text

    assert PATH in [item.attributes.get("href") for item in elements(jobs)]
    assert "You have not added a company yet." in page
    assert f"Show all {len(starter_companies())}<" in page
    current = [item for item in elements(page) if item.attributes.get("aria-current") == "page"]
    assert [item.attributes["href"] for item in current] == ["/jobs"]


async def test_no_starting_list_is_shown_where_there_is_none(
    app_settings: Callable[..., Settings], database: Database
) -> None:
    async with running_app(app_settings(starter_companies=False)) as app:
        await app.complete_setup()
        async with app.signed_in_client() as (client, _):
            page = (await client.get(PATH)).text

    assert "Watched from the start" not in page


async def test_a_company_is_added_read_and_removed(
    app: RunningApp, database: Database, settings: Settings, account: UUID
) -> None:
    async with app.signed_in_client() as (client, token):
        added = await post(client, token, f"  {LINK} ", f" {NAME} ")
        assert (added.status_code, added.headers["Location"]) == (303, f"{PATH}?said=added")
        page = (await client.get(added.headers["Location"])).text
        assert SAID[CompanySaid.ADDED] in page
        assert "Its jobs are being read." in page
        assert await names(database, settings, account) == [NAME]

        [board_id] = await board_ids(database)
        await refresh(database, settings, board_id, feed(greenhouse_job(1), greenhouse_job(2)))
        part = await client.get(f"{PATH}/statuses")
        assert "2 open jobs, none in your countries." in part.text
        assert "<html" not in part.text

        status = element(part.text, f"company-{board_id}-status")
        assert status.attributes["hx-swap-oob"] == "true"

        removal = element((await client.get(PATH)).text, f"company-{board_id}-remove")
        assert removal.attributes["action"] == f"{PATH}/{board_id}/remove"
        removed = await client.post(f"{PATH}/{board_id}/remove", data={"csrf_token": token})
        assert (removed.status_code, removed.headers["Location"]) == (
            303,
            f"{PATH}?said=removed",
        )
        again = await client.post(f"{PATH}/{board_id}/remove", data={"csrf_token": token})
        assert again.headers["Location"] == f"{PATH}?said=gone"
    assert await names(database, settings, account) == []


@dataclass(frozen=True)
class Mistake:
    link: str
    name: str
    field: str
    words: str


@pytest.mark.parametrize(
    "case",
    [
        Mistake("", NAME, "link", "Paste the link to the company"),
        Mistake("   ", NAME, "link", "Paste the link to the company"),
        Mistake(LINK, " ", "company", "Enter the name of the company."),
        Mistake(LINK, "\u200b", "company", "Enter the name of the company."),
        Mistake(LINK, "x" * 101, "company", "Use 100 characters at most"),
        Mistake("orchard", NAME, "link", "This is not a link."),
        Mistake("https://orchard.example.com/jobs", NAME, "link", "Jobs can be read only from"),
        Mistake("https://jobs.lever.co/", NAME, "link", "does not say which company"),
        Mistake("https://jobs.lever.co/a%2Fb", NAME, "link", "does not say which company"),
    ],
)
async def test_what_cannot_be_added_is_said_at_its_field(
    app: RunningApp, database: Database, account: UUID, case: Mistake
) -> None:
    async with app.signed_in_client() as (client, token):
        response = await post(client, token, case.link, case.name)

    assert response.status_code == 422
    assert "Nothing has been added." in response.text
    assert case.words in response.text
    entered = {"link": case.link, "company": case.name}
    for identifier, value in entered.items():
        shown = element(response.text, identifier).attributes
        assert shown.get("value") == value or not value
        assert (shown.get("aria-invalid") == "true") == (identifier == case.field)
    assert await board_ids(database) == []


async def test_both_mistakes_are_told_at_once(app: RunningApp, account: UUID) -> None:
    async with app.signed_in_client() as (client, token):
        response = await client.post(PATH, data={"csrf_token": token})

    assert response.status_code == 422
    for identifier in ("link", "company"):
        assert element(response.text, identifier).attributes["aria-invalid"] == "true"


async def test_the_limit_is_told(
    app: RunningApp, account: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(added_companies, "ADDED_COMPANIES_MAX", 0)
    async with app.signed_in_client() as (client, token):
        response = await post(client, token, LINK, NAME)

    assert response.status_code == 422
    assert "You can add 100 companies at most." in response.text


async def test_a_name_is_shown_as_text(app: RunningApp, account: UUID) -> None:
    async with app.signed_in_client() as (client, token):
        await post(client, token, LINK, "<b>Bold</b>")
        page = (await client.get(PATH)).text

    assert "<b>Bold" not in page
    assert "&lt;b&gt;Bold&lt;/b&gt;" in page


async def test_another_persons_company_is_out_of_reach(
    app: RunningApp, database: Database, settings: Settings, account: UUID
) -> None:
    await app.complete_setup(OTHER_PERSON)
    async with (
        app.signed_in_client() as (client, token),
        app.signed_in_client(OTHER_PERSON) as (other, other_token),
    ):
        await post(client, token, LINK, NAME)
        [board_id] = await board_ids(database)

        assert NAME not in (await other.get(PATH)).text
        response = await other.post(f"{PATH}/{board_id}/remove", data={"csrf_token": other_token})

    assert response.headers["Location"] == f"{PATH}?said=gone"
    assert await names(database, settings, account) == [NAME]


async def test_only_a_signed_in_person_with_a_token_changes_the_companies(
    app: RunningApp, database: Database, settings: Settings, account: UUID
) -> None:
    removal = f"{PATH}/{uuid4()}/remove"
    async with app.client() as stranger:
        for path in (PATH, f"{PATH}/statuses"):
            assert (await stranger.get(path)).headers["Location"].startswith("/login")
        for path in (PATH, removal):
            assert (await stranger.post(path)).status_code in (303, 403)
    async with app.signed_in_client() as (client, _):
        assert (await post(client, "wrong", LINK, NAME)).status_code == 403
        assert (await client.post(removal)).status_code == 403
        assert (await client.get(removal)).status_code == 405
    assert await names(database, settings, account) == []


async def test_an_address_that_names_no_board_is_not_found(app: RunningApp, account: UUID) -> None:
    async with app.signed_in_client() as (client, token):
        response = await client.post(f"{PATH}/orchard/remove", data={"csrf_token": token})
        page = await client.get(f"{PATH}?said=<b>hello</b>")

    assert response.status_code in (404, 422)
    assert page.status_code == 200
    assert "hello" not in page.text


async def test_a_reading_reaches_the_open_pages_of_who_added_the_company(
    app: RunningApp, database: Database, settings: Settings, account: UUID
) -> None:
    async with (
        app.signed_in_client() as (client, token),
        app.signed_in_client(OTHER_PERSON) as (other, other_token),
        event_stream(client) as events,
        event_stream(other) as other_events,
    ):
        await next_event(events)
        await next_event(other_events)
        await post(client, token, LINK, NAME)
        [board_id] = await board_ids(database)
        await refresh(database, settings, board_id, feed())
        told = await next_event(events)

        await other.post("/agent/pause", data={"csrf_token": other_token})
        other_told = await next_event(other_events)

    assert (told.event, other_told.event) == ("jobs", "state")
    assert told.id
    assert other_told.id
    assert int(told.id) < int(other_told.id)


def company(**changes: object) -> AddedCompany:
    known: dict[str, object] = {
        "board_id": uuid4(),
        "company": NAME,
        "last_checked_at": CHECKED,
        "last_succeeded_at": CHECKED,
        "last_failure": None,
        "open_jobs": 0,
        "in_countries": 0,
    }
    return AddedCompany.model_validate(known | changes)


@pytest.mark.parametrize(
    ("open_jobs", "in_countries", "words"),
    [
        (0, 0, "No open jobs right now."),
        (1, 1, "1 open job, in your countries."),
        (1, 0, "1 open job, none in your countries."),
        (2, 2, "2 open jobs, all in your countries."),
        (1200, 1100, "1,200 open jobs, 1,100 in your countries."),
    ],
)
def test_the_jobs_of_a_company_are_counted_in_words(
    open_jobs: int, in_countries: int, words: str
) -> None:
    card = company_card(company(open_jobs=open_jobs, in_countries=in_countries))

    assert (card.status, card.is_problem) == (words, False)


@pytest.mark.parametrize("failure", get_args(FeedFailure.__value__))
def test_every_failure_is_told_in_plain_words(failure: str) -> None:
    first = company_card(company(last_failure=failure, last_succeeded_at=None))
    later = company_card(company(last_failure=failure, open_jobs=3, in_countries=3))

    assert first.is_problem
    assert failure not in first.status
    assert "_" not in first.status
    assert later.status == f"3 open jobs, all in your countries. {first.status}"


def test_a_company_that_was_read_before_it_was_removed_is_being_read_again() -> None:
    assert company_card(company(last_checked_at=None)).status.startswith("Its jobs are being read.")


def test_every_outcome_has_its_words() -> None:
    assert set(SAID) == set(CompanySaid)
