import logging

from celery import signals

from applywell.config import Settings
from applywell.logs import configure_logging
from applywell.worker.log_filters import BrokerOutageFilter
from applywell.worker.runtime import WorkerRuntime, close_runtime, open_runtime


def connect_process_signals(settings: Settings, runtime_type: type[WorkerRuntime]) -> None:
    def use_application_logging(**_: object) -> None:
        configure_logging(settings.log_level)
        logging.getLogger("celery.beat").addFilter(BrokerOutageFilter())

    def open_process_runtime(**_: object) -> None:
        open_runtime(runtime_type(settings))

    def close_process_runtime(**_: object) -> None:
        close_runtime()

    signals.setup_logging.connect(use_application_logging, weak=False)
    signals.worker_process_init.connect(open_process_runtime, weak=False)
    signals.worker_process_shutdown.connect(close_process_runtime, weak=False)
