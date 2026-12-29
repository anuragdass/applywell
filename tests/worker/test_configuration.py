import asyncio
import os
import sys
import time
from datetime import timedelta

import pytest
from kombu.exceptions import OperationalError
from pydantic import SecretStr

from applywell.config import Settings
from applywell.worker.account_email_tasks import (
    SEND_ACCOUNT_EMAIL_TASK,
    SWEEP_ACCOUNT_EMAILS_TASK,
)
from applywell.worker.alert_tasks import SEND_ALERT_TASK, SWEEP_ALERTS_TASK
from applywell.worker.application_tasks import (
    PREPARE_APPLICATION_TASK,
    SWEEP_APPLICATIONS_TASK,
)
from applywell.worker.autopilot_tasks import CHOOSE_JOBS_TASK, SWEEP_AUTOPILOTS_TASK
from applywell.worker.broker import broker_url
from applywell.worker.comparison_tasks import SWEEP_COMPARISONS_TASK
from applywell.worker.factory import create_celery
from applywell.worker.form_tasks import READ_FORM_TASK, SWEEP_FORMS_TASK
from applywell.worker.interview_tasks import PREPARE_INTERVIEW_TASK, SWEEP_INTERVIEWS_TASK
from applywell.worker.posting_tasks import READ_POSTING_TASK, SWEEP_POSTINGS_TASK
from applywell.worker.queues import CHECK_BROWSER_TASK, SEND_APPLICATION_TASK
from applywell.worker.recruiter_email_tasks import (
    PREPARE_RECRUITER_EMAIL_TASK,
    SEND_RECRUITER_EMAIL_TASK,
    SWEEP_RECRUITER_EMAILS_TASK,
)
from applywell.worker.resume_tasks import READ_RESUME_TASK, SWEEP_RESUMES_TASK
from applywell.worker.runtime import WorkerRuntime
from applywell.worker.skill_tasks import MATCH_SKILLS_TASK, SWEEP_SKILL_MATCHES_TASK
from applywell.worker.submission_tasks import SWEEP_SUBMISSIONS_TASK
from applywell.worker.tasks import (
    HEARTBEAT_TASK,
    PRUNE_EVENTS_TASK,
    PRUNE_SESSIONS_TASK,
    REFRESH_BOARD_TASK,
    SWEEP_BOARDS_TASK,
)


def test_messages_are_json_utc_late_acknowledged_without_results(settings: Settings) -> None:
    conf = create_celery(settings).conf

    assert conf.accept_content == ["json"]
    assert conf.task_serializer == "json"
    assert str(conf.timezone) == "UTC"
    assert conf.result_backend is None
    assert conf.task_ignore_result
    assert conf.task_acks_late
    assert conf.task_reject_on_worker_lost
    assert conf.worker_prefetch_multiplier == 1
    assert conf.broker_transport_options["visibility_timeout"] > conf.task_time_limit


def test_the_broker_password_is_escaped_and_masked(settings: Settings) -> None:
    changed = settings.model_copy(update={"redis_password": SecretStr("p@ss:word/#?")})

    assert "p%40ss%3Aword%2F%23%3F@" in broker_url(changed)
    with create_celery(changed).connection() as connection:
        assert "ss" not in connection.as_uri().split("@")[0].removeprefix("redis://")


@pytest.mark.parametrize("database", [0, 7])
def test_the_broker_uses_the_configured_redis_database(settings: Settings, database: int) -> None:
    changed = settings.model_copy(update={"redis_database": database})

    assert broker_url(changed).endswith(f":{changed.redis_port}/{database}")


def test_publishing_fails_quickly_when_the_broker_is_down(settings: Settings) -> None:
    app = create_celery(settings.model_copy(update={"redis_port": 1, "redis_timeout_seconds": 1}))
    started = time.monotonic()

    with pytest.raises(OperationalError):
        app.send_task(HEARTBEAT_TASK)

    assert time.monotonic() - started < 10


def test_beat_schedules_each_task_at_its_interval_and_lets_it_expire(settings: Settings) -> None:
    changed = settings.model_copy(
        update={
            "heartbeat_interval_seconds": 2,
            "events_prune_interval_seconds": 30,
            "sessions_prune_interval_seconds": 90,
            "board_sweep_interval_seconds": 45,
            "resume_sweep_interval_seconds": 20,
            "skill_match_sweep_interval_seconds": 7,
            "posting_sweep_interval_seconds": 25,
            "posting_comparison_sweep_interval_seconds": 6,
            "application_form_sweep_interval_seconds": 4,
            "application_sweep_interval_seconds": 3,
            "submission_sweep_interval_seconds": 8,
            "autopilot_sweep_interval_seconds": 9,
            "account_email_sweep_interval_seconds": 11,
        }
    )

    assert {
        entry["task"]: (entry["schedule"], entry["options"])
        for entry in create_celery(changed).conf.beat_schedule.values()
    } == {
        HEARTBEAT_TASK: (timedelta(seconds=2), {"expires": 2}),
        PRUNE_EVENTS_TASK: (timedelta(seconds=30), {"expires": 30}),
        PRUNE_SESSIONS_TASK: (timedelta(seconds=90), {"expires": 90}),
        SWEEP_BOARDS_TASK: (timedelta(seconds=45), {"expires": 45}),
        SWEEP_RESUMES_TASK: (timedelta(seconds=20), {"expires": 20}),
        SWEEP_SKILL_MATCHES_TASK: (timedelta(seconds=7), {"expires": 7}),
        SWEEP_POSTINGS_TASK: (timedelta(seconds=25), {"expires": 25}),
        SWEEP_COMPARISONS_TASK: (timedelta(seconds=6), {"expires": 6}),
        SWEEP_FORMS_TASK: (timedelta(seconds=4), {"expires": 4}),
        SWEEP_APPLICATIONS_TASK: (timedelta(seconds=3), {"expires": 3}),
        SWEEP_INTERVIEWS_TASK: (timedelta(seconds=3), {"expires": 3}),
        SWEEP_SUBMISSIONS_TASK: (timedelta(seconds=8), {"expires": 8}),
        SWEEP_AUTOPILOTS_TASK: (timedelta(seconds=9), {"expires": 9}),
        SWEEP_RECRUITER_EMAILS_TASK: (timedelta(seconds=8), {"expires": 8}),
        SWEEP_ACCOUNT_EMAILS_TASK: (timedelta(seconds=11), {"expires": 11}),
        SWEEP_ALERTS_TASK: (timedelta(seconds=15), {"expires": 15}),
    }


def test_slow_work_has_its_own_queues_and_limits(
    settings: Settings,
) -> None:
    app = create_celery(
        settings.model_copy(
            update={
                "slow_task_soft_time_limit_seconds": 200,
                "slow_task_time_limit_seconds": 250,
            }
        )
    )

    assert app.amqp.router.route({}, REFRESH_BOARD_TASK)["queue"].name == "boards"
    assert app.amqp.router.route({}, READ_RESUME_TASK)["queue"].name == "resumes"
    assert app.amqp.router.route({}, READ_POSTING_TASK)["queue"].name == "postings"
    assert app.amqp.router.route({}, PREPARE_APPLICATION_TASK)["queue"].name == "applications"
    assert app.amqp.router.route({}, PREPARE_INTERVIEW_TASK)["queue"].name == "applications"
    for task in (PREPARE_RECRUITER_EMAIL_TASK, SEND_RECRUITER_EMAIL_TASK):
        assert app.amqp.router.route({}, task)["queue"].name == "applications"
    for task in (
        HEARTBEAT_TASK,
        SWEEP_BOARDS_TASK,
        SWEEP_RESUMES_TASK,
        SWEEP_SKILL_MATCHES_TASK,
        MATCH_SKILLS_TASK,
        SWEEP_POSTINGS_TASK,
        SWEEP_FORMS_TASK,
        READ_FORM_TASK,
        SWEEP_APPLICATIONS_TASK,
        SWEEP_INTERVIEWS_TASK,
        SWEEP_RECRUITER_EMAILS_TASK,
        SWEEP_ALERTS_TASK,
        SEND_ALERT_TASK,
        SWEEP_ACCOUNT_EMAILS_TASK,
        SEND_ACCOUNT_EMAIL_TASK,
        SWEEP_AUTOPILOTS_TASK,
        CHOOSE_JOBS_TASK,
        PRUNE_EVENTS_TASK,
    ):
        assert app.amqp.router.route({}, task)["queue"].name == "celery"
    for name in (
        REFRESH_BOARD_TASK,
        READ_RESUME_TASK,
        READ_POSTING_TASK,
        PREPARE_APPLICATION_TASK,
        PREPARE_INTERVIEW_TASK,
        PREPARE_RECRUITER_EMAIL_TASK,
        SEND_RECRUITER_EMAIL_TASK,
    ):
        slow = app.tasks[name]
        assert (slow.soft_time_limit, slow.time_limit, slow.max_retries) == (200, 250, 0)
    assert app.tasks[HEARTBEAT_TASK].time_limit == settings.task_time_limit_seconds


def test_browser_work_has_its_own_queue(settings: Settings) -> None:
    app = create_celery(settings)

    assert app.amqp.router.route({}, CHECK_BROWSER_TASK)["queue"].name == "browser"
    assert app.amqp.router.route({}, SEND_APPLICATION_TASK)["queue"].name == "browser"


async def imported(script: str, **environment: str) -> str:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        script,
        env=os.environ | environment,
        stdout=asyncio.subprocess.PIPE,
    )
    async with asyncio.timeout(60):
        output, _ = await process.communicate()
    assert process.returncode == 0
    return output.decode().strip()


@pytest.mark.usefixtures("required_environment")
async def test_the_other_workers_start_where_playwright_is_not_installed() -> None:
    script = """
import sys

sys.modules["playwright"] = None
from applywell.worker.app import app

app.loader.import_default_modules()
print("imported")
"""

    assert await imported(script) == "imported"


@pytest.mark.usefixtures("required_environment")
async def test_the_browser_worker_has_a_process_per_session_and_browser_limits() -> None:
    script = """
from applywell.worker.browser_app import app

app.loader.import_default_modules()
conf = app.conf
print(conf.worker_concurrency, conf.task_soft_time_limit, conf.task_time_limit,
      "applywell.check_browser" in app.tasks, "applywell.send_application" in app.tasks)
"""

    printed = await imported(
        script,
        BROWSER_SESSIONS_AT_ONCE="3",
        BROWSER_TASK_SOFT_TIME_LIMIT_SECONDS="800",
        BROWSER_TASK_TIME_LIMIT_SECONDS="900",
        SUBMISSION_LEASE_SECONDS="960",
    )

    assert printed == "3 800 900 True True"


def test_a_worker_process_keeps_one_http_client_until_it_closes(settings: Settings) -> None:
    runtime = WorkerRuntime(settings)
    http = runtime.http

    assert not http.is_closed
    runtime.close()
    assert http.is_closed


def test_retry_limits_come_from_the_settings(settings: Settings) -> None:
    app = create_celery(
        settings.model_copy(
            update={
                "prune_max_retries": 7,
                "broker_publish_max_retries": 4,
                "broker_publish_retry_interval_seconds": 0.5,
            }
        )
    )

    assert app.tasks[PRUNE_EVENTS_TASK].max_retries == 7
    assert app.tasks[PRUNE_SESSIONS_TASK].max_retries == 7
    assert app.tasks[HEARTBEAT_TASK].max_retries == 0
    assert app.conf.task_publish_retry_policy == {
        "max_retries": 4,
        "interval_start": 0,
        "interval_step": 0.5,
        "interval_max": 0.5,
    }
