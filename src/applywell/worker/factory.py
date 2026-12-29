import tempfile
from datetime import timedelta
from pathlib import Path

from celery import Celery

from applywell.config import Settings
from applywell.worker.account_email_tasks import SWEEP_ACCOUNT_EMAILS_TASK
from applywell.worker.alert_tasks import SWEEP_ALERTS_TASK
from applywell.worker.application_tasks import PREPARE_APPLICATION_TASK, SWEEP_APPLICATIONS_TASK
from applywell.worker.autopilot_tasks import SWEEP_AUTOPILOTS_TASK
from applywell.worker.broker import broker_transport_options, broker_url
from applywell.worker.comparison_tasks import SWEEP_COMPARISONS_TASK
from applywell.worker.form_tasks import SWEEP_FORMS_TASK
from applywell.worker.interview_tasks import PREPARE_INTERVIEW_TASK, SWEEP_INTERVIEWS_TASK
from applywell.worker.posting_tasks import READ_POSTING_TASK, SWEEP_POSTINGS_TASK
from applywell.worker.queues import (
    APPLICATION_QUEUE,
    BOARD_QUEUE,
    BROWSER_QUEUE,
    CHECK_BROWSER_TASK,
    POSTING_QUEUE,
    RESUME_QUEUE,
    SEND_APPLICATION_TASK,
)
from applywell.worker.recruiter_email_tasks import (
    PREPARE_RECRUITER_EMAIL_TASK,
    SEND_RECRUITER_EMAIL_TASK,
    SWEEP_RECRUITER_EMAILS_TASK,
)
from applywell.worker.resume_tasks import READ_RESUME_TASK, SWEEP_RESUMES_TASK
from applywell.worker.skill_tasks import SWEEP_SKILL_MATCHES_TASK
from applywell.worker.submission_tasks import SWEEP_SUBMISSIONS_TASK
from applywell.worker.tasks import (
    HEARTBEAT_TASK,
    PRUNE_EVENTS_TASK,
    PRUNE_SESSIONS_TASK,
    REFRESH_BOARD_TASK,
    SWEEP_BOARDS_TASK,
)

BEAT_SCHEDULE_FILE = Path(tempfile.gettempdir()) / "celerybeat-schedule"


def periodic(task: str, seconds: float) -> dict[str, object]:
    return {"task": task, "schedule": timedelta(seconds=seconds), "options": {"expires": seconds}}


def create_celery(settings: Settings) -> Celery:
    app = Celery(
        "applywell",
        include=[
            "applywell.worker.tasks",
            "applywell.worker.resume_tasks",
            "applywell.worker.skill_tasks",
            "applywell.worker.posting_tasks",
            "applywell.worker.comparison_tasks",
            "applywell.worker.form_tasks",
            "applywell.worker.application_tasks",
            "applywell.worker.interview_tasks",
            "applywell.worker.account_email_tasks",
            "applywell.worker.alert_tasks",
            "applywell.worker.submission_tasks",
            "applywell.worker.autopilot_tasks",
            "applywell.worker.recruiter_email_tasks",
        ],
        set_as_current=True,
    )
    slow_limits = {
        "soft_time_limit": settings.slow_task_soft_time_limit_seconds,
        "time_limit": settings.slow_task_time_limit_seconds,
    }
    app.conf.update(
        broker_url=broker_url(settings),
        broker_connection_timeout=settings.redis_timeout_seconds,
        broker_connection_retry_on_startup=True,
        broker_connection_max_retries=None,
        broker_pool_acquire_timeout=settings.redis_timeout_seconds,
        broker_transport_options=broker_transport_options(settings),
        task_publish_retry_policy={
            "max_retries": settings.broker_publish_max_retries,
            "interval_start": 0,
            "interval_step": settings.broker_publish_retry_interval_seconds,
            "interval_max": settings.broker_publish_retry_interval_seconds,
        },
        task_annotations={
            PRUNE_EVENTS_TASK: {"max_retries": settings.prune_max_retries},
            PRUNE_SESSIONS_TASK: {"max_retries": settings.prune_max_retries},
            REFRESH_BOARD_TASK: slow_limits,
            READ_RESUME_TASK: slow_limits,
            READ_POSTING_TASK: slow_limits,
            PREPARE_APPLICATION_TASK: slow_limits,
            PREPARE_INTERVIEW_TASK: slow_limits,
            PREPARE_RECRUITER_EMAIL_TASK: slow_limits,
            SEND_RECRUITER_EMAIL_TASK: slow_limits,
        },
        task_routes={
            REFRESH_BOARD_TASK: {"queue": BOARD_QUEUE},
            READ_RESUME_TASK: {"queue": RESUME_QUEUE},
            READ_POSTING_TASK: {"queue": POSTING_QUEUE},
            PREPARE_APPLICATION_TASK: {"queue": APPLICATION_QUEUE},
            PREPARE_INTERVIEW_TASK: {"queue": APPLICATION_QUEUE},
            PREPARE_RECRUITER_EMAIL_TASK: {"queue": APPLICATION_QUEUE},
            SEND_RECRUITER_EMAIL_TASK: {"queue": APPLICATION_QUEUE},
            CHECK_BROWSER_TASK: {"queue": BROWSER_QUEUE},
            SEND_APPLICATION_TASK: {"queue": BROWSER_QUEUE},
        },
        task_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        enable_utc=True,
        task_ignore_result=True,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        task_soft_time_limit=settings.task_soft_time_limit_seconds,
        task_time_limit=settings.task_time_limit_seconds,
        worker_prefetch_multiplier=1,
        worker_concurrency=settings.worker_concurrency,
        worker_cancel_long_running_tasks_on_connection_loss=True,
        worker_soft_shutdown_timeout=settings.worker_soft_shutdown_seconds,
        beat_schedule_filename=str(BEAT_SCHEDULE_FILE),
        beat_max_loop_interval=settings.heartbeat_interval_seconds,
        beat_enable_remote_control=True,
        beat_remote_control_max_tick_age=settings.heartbeat_timeout_seconds,
        beat_schedule={
            "heartbeat": periodic(HEARTBEAT_TASK, settings.heartbeat_interval_seconds),
            "sweep-boards": periodic(SWEEP_BOARDS_TASK, settings.board_sweep_interval_seconds),
            "sweep-resumes": periodic(SWEEP_RESUMES_TASK, settings.resume_sweep_interval_seconds),
            "sweep-skill-matches": periodic(
                SWEEP_SKILL_MATCHES_TASK, settings.skill_match_sweep_interval_seconds
            ),
            "sweep-postings": periodic(
                SWEEP_POSTINGS_TASK, settings.posting_sweep_interval_seconds
            ),
            "sweep-comparisons": periodic(
                SWEEP_COMPARISONS_TASK, settings.posting_comparison_sweep_interval_seconds
            ),
            "sweep-forms": periodic(
                SWEEP_FORMS_TASK, settings.application_form_sweep_interval_seconds
            ),
            "sweep-applications": periodic(
                SWEEP_APPLICATIONS_TASK, settings.application_sweep_interval_seconds
            ),
            "sweep-interviews": periodic(
                SWEEP_INTERVIEWS_TASK, settings.application_sweep_interval_seconds
            ),
            "sweep-submissions": periodic(
                SWEEP_SUBMISSIONS_TASK, settings.submission_sweep_interval_seconds
            ),
            "sweep-autopilots": periodic(
                SWEEP_AUTOPILOTS_TASK, settings.autopilot_sweep_interval_seconds
            ),
            "sweep-account-emails": periodic(
                SWEEP_ACCOUNT_EMAILS_TASK, settings.account_email_sweep_interval_seconds
            ),
            "sweep-recruiter-emails": periodic(
                SWEEP_RECRUITER_EMAILS_TASK, settings.submission_sweep_interval_seconds
            ),
            "sweep-alerts": periodic(SWEEP_ALERTS_TASK, settings.alert_sweep_interval_seconds),
            "prune-events": periodic(PRUNE_EVENTS_TASK, settings.events_prune_interval_seconds),
            "prune-sessions": periodic(
                PRUNE_SESSIONS_TASK, settings.sessions_prune_interval_seconds
            ),
        },
    )
    return app
