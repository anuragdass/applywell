import logging

from celery import signals

from applywell.logs import configure_logging
from applywell.startup import settings_or_exit
from applywell.worker.factory import create_celery
from applywell.worker.log_filters import BrokerOutageFilter
from applywell.worker.runtime import close_runtime, open_runtime

settings = settings_or_exit()
app = create_celery(settings)


@signals.setup_logging.connect
def use_application_logging(**_: object) -> None:
    configure_logging(settings.log_level)
    logging.getLogger("celery.beat").addFilter(BrokerOutageFilter())


@signals.worker_process_init.connect
def open_process_runtime(**_: object) -> None:
    open_runtime(settings)


@signals.worker_process_shutdown.connect
def close_process_runtime(**_: object) -> None:
    close_runtime()
