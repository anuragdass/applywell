from uuid import UUID

import pytest
from pydantic import JsonValue

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.schemas.job_boards import RefreshSummary
from applywell.schemas.jobs import URL_MAX_LENGTH
from applywell.schemas.profile import Markets
from applywell.services.profile import save_user_fact
from tests.job_feeds import greenhouse_job
from tests.services.test_job_boards import add, feed, refresh, stored_postings

JOB_URL = "https://jobs.example.com/"


@pytest.fixture
async def american(database: Database, account_id: UUID) -> UUID:
    await save_user_fact(account_id, Markets(markets=frozenset({"us"})), database=database)
    return account_id


def url_stored_at(length: int) -> str:
    # Each accented letter is stored as six characters.
    letters, rest = divmod(length - len(JOB_URL), 6)
    return JOB_URL + "é" * letters + "a" * rest


async def test_an_address_is_accepted_up_to_the_length_it_is_stored_at(
    database: Database, settings: Settings, american: UUID
) -> None:
    board_id = await add(database)
    place: JsonValue = {"name": "Austin, TX"}
    longest, too_long = url_stored_at(URL_MAX_LENGTH), url_stored_at(URL_MAX_LENGTH + 1)

    summary = await refresh(
        database,
        settings,
        board_id,
        feed(
            greenhouse_job(1, location=place, absolute_url=longest),
            greenhouse_job(2, location=place, absolute_url=too_long),
        ),
    )

    assert len(too_long) < URL_MAX_LENGTH
    assert summary == RefreshSummary(new=1, rejected=1)
    assert [len(posting.url) for posting in (await stored_postings(database)).values()] == [
        URL_MAX_LENGTH
    ]
