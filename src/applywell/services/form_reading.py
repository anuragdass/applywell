"""Reads the application forms of the jobs people want to apply to."""

from collections.abc import Callable, Mapping
from typing import Final, Protocol

import httpx2

from applywell.clients.ashby import AshbyClient
from applywell.clients.greenhouse import GreenhouseClient
from applywell.clients.job_feed import BoardUnavailableError, JobFeedError
from applywell.clients.lever import LeverClient
from applywell.config import Settings
from applywell.db.application_forms import keep_form, record_form_failure
from applywell.db.connection import Database
from applywell.schemas.application_forms import ApplicationForm, FormClaim
from applywell.schemas.job_boards import JobBoardAddress
from applywell.schemas.jobs import FeedFailure, Platform

# A restart or deploy can interrupt one reading; a second in a row points at the form itself.
_READINGS_BEFORE_GIVING_UP = 2


class _FormReader(Protocol):
    async def read_application_form(
        self, board: JobBoardAddress, job_id: str
    ) -> ApplicationForm: ...


_READERS: Final[Mapping[Platform, Callable[[httpx2.AsyncClient, Settings], _FormReader]]] = {
    "ashby": AshbyClient,
    "greenhouse": GreenhouseClient,
    "lever": LeverClient,
}


async def read_form(
    board: JobBoardAddress, job_id: str, *, http: httpx2.AsyncClient, settings: Settings
) -> ApplicationForm:
    reader = _READERS[board.platform](http, settings)
    return await reader.read_application_form(board, job_id)


async def read_claimed_form(
    claim: FormClaim, *, database: Database, http: httpx2.AsyncClient, settings: Settings
) -> None:
    try:
        form = await read_form(claim.board, claim.job_id, http=http, settings=settings)
    except JobFeedError as error:
        asked_to_wait = error.retry_after_seconds if isinstance(error, BoardUnavailableError) else 0
        wait = max(settings.application_form_retry_seconds, asked_to_wait or 0)
        async with database.unit_of_work() as session:
            await record_form_failure(session, claim, error.code, wait)
        raise
    async with database.unit_of_work() as session:
        await keep_form(session, claim, form)


async def put_off_if_interrupted(
    claim: FormClaim, *, database: Database, settings: Settings
) -> bool:
    if claim.attempt <= _READINGS_BEFORE_GIVING_UP:
        return False
    await put_off(claim, "read_interrupted", database=database, settings=settings)
    return True


async def put_off(
    claim: FormClaim, failure: FeedFailure, *, database: Database, settings: Settings
) -> None:
    async with database.unit_of_work() as session:
        await record_form_failure(session, claim, failure, settings.application_form_retry_seconds)
