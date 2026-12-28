from celery import signals

from applywell.startup import settings_or_exit
from applywell.worker.browser_runtime import BrowserWorkerRuntime
from applywell.worker.factory import create_celery
from applywell.worker.process import connect_process_signals
from applywell.worker.queues import CHECK_BROWSER_TASK

settings = settings_or_exit()
app = create_celery(settings)
# Each process holds one browser session at a time, so their number is the limit on sessions.
app.conf.worker_concurrency = settings.browser_sessions_at_once
# Defaults and not entries by name: no browser task can then fall back to the limits of quick work.
app.conf.task_soft_time_limit = settings.browser_task_soft_time_limit_seconds
app.conf.task_time_limit = settings.browser_task_time_limit_seconds
app.conf.include = [
    *app.conf.include,
    "applywell.worker.browser_tasks",
    "applywell.worker.sending_tasks",
]
connect_process_signals(settings, BrowserWorkerRuntime)


@signals.worker_ready.connect
def check_the_browser(**_: object) -> None:
    app.send_task(CHECK_BROWSER_TASK)
