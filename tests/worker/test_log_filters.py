import logging
from types import TracebackType

import pytest
from celery.beat import SchedulingError
from kombu.exceptions import OperationalError

from job_agent.worker.log_filters import BrokerOutageFilter

type ExcInfo = tuple[type[BaseException], BaseException, TracebackType | None]


def failure_while_handling(cause: Exception, wrapper: type[Exception]) -> ExcInfo:
    try:
        try:
            raise cause
        except Exception as caught:
            raise wrapper("could not apply the task") from caught
    except Exception as error:
        return type(error), error, error.__traceback__


def beat_error(exc_info: ExcInfo) -> logging.LogRecord:
    return logging.LogRecord(
        "celery.beat", logging.ERROR, __file__, 1, "Message Error: %s", ("boom",), exc_info
    )


@pytest.mark.parametrize(
    "exc_info",
    [
        failure_while_handling(ValueError("not serialisable"), SchedulingError),
        failure_while_handling(OperationalError("refused"), RuntimeError),
    ],
)
def test_other_beat_errors_keep_their_level_and_traceback(exc_info: ExcInfo) -> None:
    record = beat_error(exc_info)

    assert BrokerOutageFilter().filter(record)

    assert (record.levelno, record.levelname) == (logging.ERROR, "ERROR")
    assert record.exc_info == exc_info
    assert record.getMessage() == "Message Error: boom"


def test_an_unreachable_broker_is_one_warning_line() -> None:
    record = beat_error(failure_while_handling(OperationalError("refused"), SchedulingError))

    assert BrokerOutageFilter().filter(record)

    assert (record.levelno, record.levelname) == (logging.WARNING, "WARNING")
    assert record.exc_info is None
    assert record.getMessage() == "could not apply the task"
