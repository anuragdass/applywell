from collections.abc import Generator
from pathlib import Path

import pytest
from celery import Celery

from applywell.config import Settings
from applywell.schemas.applications import WantedJob
from applywell.schemas.recruiter_emails import EmailText
from applywell.worker.recruiter_email_tasks import (
    PREPARE_RECRUITER_EMAIL_TASK,
    SEND_RECRUITER_EMAIL_TASK,
)
from tests.clients.model_server import ModelServer, model_server
from tests.conftest import eventually
from tests.services.emailing import ADDRESS, KEY, MEERA, Mailing, board_id, job, mailing
from tests.worker.test_application_processes import ENVIRONMENT
from tests.worker.test_board_refresh_processes import logged
from tests.worker.test_resume_reading_processes import LIMITS, slow_worker
from tests.worker.test_worker_processes import celery_process

__all__ = ["board_id", "job", "mailing"]

MODULE = "tests.worker.fake_mailboxes"
APPLY = "Send your resume to jobs@orchard.example."


@pytest.fixture
def ai(settings: Settings) -> Settings:
    """Of the environment as it is, since the workers get the same one."""
    return settings


@pytest.fixture
def server() -> Generator[ModelServer]:
    with model_server() as server:
        server.tool_name = "SortedAddresses"
        server.answer = '{"addresses": [{"address": 1, "purpose": "applying", "first_name": ""}]}'
        yield server


@pytest.fixture
def environment(tmp_path: Path) -> dict[str, str]:
    return ENVIRONMENT | {
        "ENCRYPTION_KEYS": KEY.get_secret_value(),
        "RECRUITER_EMAIL_TIMEOUT_SECONDS": "1",
        "WORKDAY_DETAILS_SECONDS": "0",
        "SLOW_TASK_DEADLINE_SECONDS": "40",
        "SLOW_TASK_SOFT_TIME_LIMIT_SECONDS": "41",
        "SLOW_TASK_TIME_LIMIT_SECONDS": "42",
        "BOARD_REFRESH_LEASE_SECONDS": "43",
        "RESUME_READING_LEASE_SECONDS": "43",
        "APPLICATION_LEASE_SECONDS": "43",
        "SENT_EMAILS": str(tmp_path / "sent"),
    }


def arguments(job: WantedJob) -> list[str]:
    return [str(job.account_id), str(job.posting_id)]


@pytest.mark.usefixtures("broker")
async def test_beat_and_the_workers_write_an_email_and_send_it_once_approved(
    mailing: Mailing,
    celery_app: Celery,
    server: ModelServer,
    environment: dict[str, str],
    tmp_path: Path,
) -> None:
    await mailing.post_says(APPLY)
    limits = LIMITS | environment
    quick = ("worker", "--hostname", "sweeping@probe", "--queues", "celery")

    async def is_written() -> bool:
        view = await mailing.view()
        return view.email is not None and view.email.state == "to_check"

    async def is_sent() -> bool:
        return await mailing.state() == ("sent", None)

    async with (
        slow_worker(celery_app, tmp_path / "slow.log", server, MODULE, **environment),
        celery_process(tmp_path / "quick.log", *quick, **limits),
        celery_process(
            tmp_path / "beat.log", "beat", "--schedule", str(tmp_path / "schedule"), **limits
        ),
    ):
        await eventually(is_written, 60)
        assert not (tmp_path / "sent").exists()
        assert await mailing.approve()
        await eventually(is_sent, 60)

    assert (tmp_path / "sent").read_text() == f"{ADDRESS} jobs@orchard.example\n"
    assert "Traceback" not in (tmp_path / "slow.log").read_text()


@pytest.mark.usefixtures("broker")
async def test_a_used_up_quota_is_logged_and_waited_for(
    mailing: Mailing,
    celery_app: Celery,
    server: ModelServer,
    environment: dict[str, str],
    tmp_path: Path,
) -> None:
    await mailing.post_says(APPLY)
    await mailing.ask(contact=None)
    server.status = 429
    server.headers = [("retry-after", "3600")]
    log = tmp_path / "slow.log"

    async with slow_worker(celery_app, log, server, LLM_MAX_RETRIES="0", **environment):
        celery_app.send_task(PREPARE_RECRUITER_EMAIL_TASK, args=arguments(mailing.job))
        await logged(log, "not written (QuotaUsedUpError")

    record = await mailing.record()
    assert (record.state, record.unfinished_claims, record.leased_until) == ("preparing", 0, None)


@pytest.mark.usefixtures("broker")
async def test_an_email_that_broke_off_while_it_left_is_not_sent_again(
    mailing: Mailing,
    celery_app: Celery,
    server: ModelServer,
    environment: dict[str, str],
    tmp_path: Path,
) -> None:
    await mailing.write(contact=MEERA)
    await mailing.approve(text=EmailText(subject="Gardener", body="This breaks."))
    log = tmp_path / "slow.log"

    async with slow_worker(celery_app, log, server, MODULE, **environment):
        celery_app.send_task(SEND_RECRUITER_EMAIL_TASK, args=arguments(mailing.job))
        await logged(log, "something broke")

    assert await mailing.state() == ("sending", None)
    assert await mailing.to_send() == []
    assert (tmp_path / "sent").read_text().count("\n") == 1
