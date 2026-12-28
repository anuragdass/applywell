import asyncio
from collections.abc import Callable
from datetime import timedelta
from uuid import UUID

import httpx2
import pytest
from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError

from applywell.clients.job_feed import BoardUnavailableError, JobFeedError
from applywell.config import Settings
from applywell.db.agent_state import set_paused
from applywell.db.application_forms import (
    claim_form_reading,
    find_form,
    keep_form,
    postings_with_a_form_to_read,
)
from applywell.db.connection import Database
from applywell.db.models import (
    ApplicationFormRecord,
    JobBoardRecord,
    JobDecisionRecord,
    JobPostingRecord,
)
from applywell.schemas.application_forms import ApplicationForm, FormClaim
from applywell.schemas.jobs import Platform
from applywell.services.form_reading import (
    put_off,
    put_off_if_interrupted,
    read_claimed_form,
)
from tests import practice_ashby
from tests.clients.test_greenhouse_form import application, field, question
from tests.conftest import add_account, database_time
from tests.db.test_connection import checked_out
from tests.practice_lever import JOB_ID, application_page
from tests.services.test_open_jobs import Job, add_board, add_job, decide

type Respond = Callable[[httpx2.Request], httpx2.Response]

LEASE_SECONDS = 60


def respond(response: httpx2.Response) -> Respond:
    return lambda request: response


def form_page() -> httpx2.Response:
    return httpx2.Response(200, json=application(question("Favourite tree?", field("tree"))))


@pytest.fixture
async def board_id(database: Database) -> UUID:
    return await add_board(database, "example-orchard")


@pytest.fixture
async def posting_id(database: Database, board_id: UUID) -> UUID:
    return await add_job(database, board_id, "Gardener", Job(external_id="101"))


@pytest.fixture
async def wanted_id(database: Database, account_id: UUID, posting_id: UUID) -> UUID:
    await decide(database, account_id, posting_id, "apply")
    return posting_id


async def due(database: Database, limit: int = 10) -> list[UUID]:
    async with database.unit_of_work() as session:
        return list(await postings_with_a_form_to_read(session, limit))


async def try_claim(database: Database, posting_id: UUID) -> FormClaim | None:
    async with database.unit_of_work() as session:
        return await claim_form_reading(session, posting_id, LEASE_SECONDS)


async def claim(database: Database, posting_id: UUID) -> FormClaim:
    claimed = await try_claim(database, posting_id)
    assert claimed is not None
    return claimed


async def end_wait(database: Database, posting_id: UUID) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            update(ApplicationFormRecord)
            .where(ApplicationFormRecord.posting_id == posting_id)
            .values(next_reading_at=func.now())
        )


async def read(
    database: Database, settings: Settings, claimed: FormClaim, handler: Respond
) -> None:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        await read_claimed_form(claimed, database=database, http=http, settings=settings)


async def stored(database: Database, posting_id: UUID) -> ApplicationFormRecord:
    async with database.unit_of_work() as session:
        return await session.get_one(ApplicationFormRecord, posting_id)


async def stored_form(database: Database, posting_id: UUID) -> ApplicationForm | None:
    async with database.unit_of_work() as session:
        return await find_form(session, posting_id)


async def seconds_to_wait(database: Database, posting_id: UUID) -> float:
    next_reading_at = (await stored(database, posting_id)).next_reading_at
    assert next_reading_at is not None
    return (next_reading_at - await database_time(database)).total_seconds()


async def test_only_a_form_someone_wants_is_read(
    database: Database, account_id: UUID, board_id: UUID, posting_id: UUID
) -> None:
    skipped = await add_job(database, board_id, "Florist")
    await decide(database, account_id, skipped, "skip")
    assert await due(database) == []

    await decide(database, account_id, posting_id, "apply")
    assert await due(database) == [posting_id]

    await decide(database, await add_account(database, "other@example.com"), posting_id, "apply")
    assert await due(database) == [posting_id]


async def move_to(database: Database, platform: Platform, region: str | None = None) -> None:
    async with database.unit_of_work() as session:
        await session.execute(update(JobBoardRecord).values(platform=platform, region=region))


async def test_a_form_of_lever_is_read_from_its_page(
    database: Database, settings: Settings, wanted_id: UUID
) -> None:
    await move_to(database, "lever", "eu")
    async with database.unit_of_work() as session:
        await session.execute(update(JobPostingRecord).values(external_id=JOB_ID))
    requested: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requested.append(str(request.url))
        return httpx2.Response(200, text=application_page())

    assert await due(database) == [wanted_id]
    await read(database, settings, await claim(database, wanted_id), handler)

    form = await stored_form(database, wanted_id)
    assert form is not None
    assert (form.platform, form.job_id, len(form.questions)) == ("lever", JOB_ID, 6)
    assert requested == [f"https://jobs.eu.lever.co/example-orchard/{JOB_ID}/apply"]


async def test_a_form_behind_an_account_is_never_asked_for(
    database: Database, wanted_id: UUID
) -> None:
    assert await due(database) == [wanted_id]

    await move_to(database, "workday", "wd5")

    assert await due(database) == []


async def test_a_form_of_ashby_is_asked_from_its_server(
    database: Database, settings: Settings, wanted_id: UUID
) -> None:
    await move_to(database, "ashby")
    async with database.unit_of_work() as session:
        await session.execute(update(JobPostingRecord).values(external_id=JOB_ID))

    assert await due(database) == [wanted_id]
    await read(
        database,
        settings,
        await claim(database, wanted_id),
        respond(httpx2.Response(200, json=practice_ashby.answer())),
    )

    form = await stored_form(database, wanted_id)
    assert form is not None
    assert (form.platform, form.job_id, len(form.questions)) == ("ashby", JOB_ID, 5)


async def test_nothing_is_read_for_a_paused_account_alone(
    database: Database, account_id: UUID, wanted_id: UUID
) -> None:
    async with database.unit_of_work() as session:
        await set_paused(session, account_id, paused=True)
    assert await due(database) == []

    await decide(database, await add_account(database, "other@example.com"), wanted_id, "apply")
    assert await due(database) == [wanted_id]


@pytest.mark.parametrize("change", ["closed_at", "reopened_at"])
async def test_a_job_that_closed_since_the_decision_is_left_out(
    database: Database, wanted_id: UUID, change: str
) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            update(JobPostingRecord).values({change: func.now() + timedelta(seconds=1)})
        )

    assert await due(database) == []


async def test_the_longest_wait_comes_first_and_the_number_is_limited(
    database: Database, account_id: UUID, board_id: UUID
) -> None:
    jobs = [await add_job(database, board_id, f"Gardener {number}") for number in range(3)]
    for age, job_id in enumerate(jobs):
        await decide(database, account_id, job_id, "apply")
        async with database.unit_of_work() as session:
            await session.execute(
                update(JobDecisionRecord)
                .where(JobDecisionRecord.posting_id == job_id)
                .values(decided_at=func.now() - timedelta(hours=age))
            )

    assert await due(database, limit=2) == [jobs[2], jobs[1]]


async def test_a_form_is_kept_as_it_was_read_and_not_read_again(
    database: Database, settings: Settings, wanted_id: UUID
) -> None:
    requested: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requested.append(request.url.path)
        return form_page()

    await read(database, settings, await claim(database, wanted_id), handler)

    form = await stored_form(database, wanted_id)
    assert form is not None
    assert (form.board, form.job_id) == ("example-orchard", "101")
    assert [asked.label for asked in form.questions] == ["Favourite tree?"]
    assert requested == ["/v1/boards/example-orchard/jobs/101"]
    record = await stored(database, wanted_id)
    assert (record.next_reading_at, record.unfinished_claims, record.failure) == (None, 0, None)
    assert record.read_at is not None
    assert await due(database) == []
    assert await try_claim(database, wanted_id) is None


async def test_a_form_that_was_never_read_is_not_found(
    database: Database, posting_id: UUID
) -> None:
    assert await stored_form(database, posting_id) is None
    await claim(database, posting_id)
    assert await stored_form(database, posting_id) is None


async def test_one_of_several_workers_gets_the_form(database: Database, wanted_id: UUID) -> None:
    claims = await asyncio.gather(*(try_claim(database, wanted_id) for _ in range(5)))

    assert len([claimed for claimed in claims if claimed]) == 1
    assert await due(database) == []
    assert LEASE_SECONDS - 10 < await seconds_to_wait(database, wanted_id) <= LEASE_SECONDS


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (httpx2.Response(503), "board_unavailable"),
        (httpx2.Response(404), "job_not_found"),
        (httpx2.Response(200, content=b"<html>"), "response_invalid"),
    ],
)
async def test_a_failed_reading_is_recorded_and_made_again_after_the_wait(
    database: Database,
    settings: Settings,
    wanted_id: UUID,
    response: httpx2.Response,
    code: str,
) -> None:
    with pytest.raises(JobFeedError) as raised:
        await read(database, settings, await claim(database, wanted_id), respond(response))

    assert raised.value.code == code

    record = await stored(database, wanted_id)
    assert (record.failure, record.unfinished_claims, record.form) == (code, 0, None)
    wait = settings.application_form_retry_seconds
    assert wait - 10 < await seconds_to_wait(database, wanted_id) <= wait
    assert await due(database) == []

    await end_wait(database, wanted_id)
    assert await due(database) == [wanted_id]
    await read(database, settings, await claim(database, wanted_id), respond(form_page()))
    assert (await stored(database, wanted_id)).failure is None
    assert await stored_form(database, wanted_id) is not None


@pytest.mark.parametrize(("asked", "waited"), [("5000", 5000), ("30", 900)])
async def test_a_longer_wait_the_platform_asks_for_is_kept(
    database: Database, settings: Settings, wanted_id: UUID, asked: str, waited: int
) -> None:
    patient = settings.model_copy(update={"application_form_retry_seconds": 900})
    busy = httpx2.Response(429, headers={"Retry-After": asked})

    with pytest.raises(BoardUnavailableError):
        await read(database, patient, await claim(database, wanted_id), respond(busy))

    assert waited - 10 < await seconds_to_wait(database, wanted_id) <= waited


async def test_a_reading_whose_lease_was_taken_over_changes_nothing(
    database: Database, settings: Settings, wanted_id: UUID
) -> None:
    late = await claim(database, wanted_id)
    await end_wait(database, wanted_id)
    current = await claim(database, wanted_id)

    await read(database, settings, late, respond(form_page()))
    await put_off(late, "read_timed_out", database=database, settings=settings)

    record = await stored(database, wanted_id)
    assert (record.next_reading_at, record.failure) == (current.leased_until, None)
    assert (record.form, record.unfinished_claims) == (None, 2)


async def test_a_form_that_was_kept_is_not_lost_to_a_late_failure(
    database: Database, settings: Settings, wanted_id: UUID
) -> None:
    claimed = await claim(database, wanted_id)
    await read(database, settings, claimed, respond(form_page()))

    await put_off(claimed, "read_timed_out", database=database, settings=settings)

    assert await stored_form(database, wanted_id) is not None


async def test_a_reading_interrupted_twice_in_a_row_waits_longer(
    database: Database, settings: Settings, wanted_id: UUID
) -> None:
    for _ in range(2):
        claimed = await claim(database, wanted_id)
        assert not await put_off_if_interrupted(claimed, database=database, settings=settings)
        await end_wait(database, wanted_id)

    third = await claim(database, wanted_id)
    assert await put_off_if_interrupted(third, database=database, settings=settings)

    record = await stored(database, wanted_id)
    assert (record.failure, record.unfinished_claims) == ("read_interrupted", 0)
    assert await seconds_to_wait(database, wanted_id) > LEASE_SECONDS


async def test_no_connection_is_held_while_the_platform_answers(
    database: Database, settings: Settings, wanted_id: UUID
) -> None:
    held: list[int] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        held.append(checked_out(database))
        return form_page()

    await read(database, settings, await claim(database, wanted_id), handler)

    assert held == [0]


async def test_the_same_form_reads_back_unchanged(
    database: Database, settings: Settings, wanted_id: UUID
) -> None:
    claimed = await claim(database, wanted_id)
    form = ApplicationForm(
        platform="greenhouse",
        board="example-orchard",
        job_id="101",
        questions=(),
        notices=(),
        unreadable=(),
    )
    async with database.unit_of_work() as session:
        await keep_form(session, claimed, form)

    assert await stored_form(database, wanted_id) == form


NOT_DUE = {"next_reading_at": None}
READ = NOT_DUE | {"read_at": func.now()}


@pytest.mark.parametrize(
    ("change", "rule"),
    [
        ({"unfinished_claims": -1}, "claims_counted"),
        (READ, "whole_result"),
        (NOT_DUE, "due_until_read"),
        (READ | {"form": {}, "failure": "job_not_found"}, "one_outcome"),
        (READ | {"form": []}, "form_object"),
    ],
)
async def test_the_database_refuses_a_contradicting_row(
    database: Database, wanted_id: UUID, change: dict[str, object], rule: str
) -> None:
    await claim(database, wanted_id)

    with pytest.raises(IntegrityError, match=rule):
        async with database.unit_of_work() as session:
            await session.execute(update(ApplicationFormRecord).values(change))
