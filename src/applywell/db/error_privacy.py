from types import TracebackType
from typing import Self

import psycopg
from celery.exceptions import SoftTimeLimitExceeded
from psycopg.pq import DiagnosticField
from sqlalchemy import Engine, event, exc
from sqlalchemy.engine import ExceptionContext

# A primary message is withheld unless its SQLSTATE class or code is known to quote nothing.
SQLSTATES_WITHOUT_DATA = ("08", "23", "25", "40", "53", "57", "42804", "55P03")
DRIVER_ERRORS_WITHOUT_DATA = (psycopg.OperationalError, psycopg.InterfaceError)
# Raised into whatever is running to stop it; callers catch them by class.
INTERRUPTIONS = (SoftTimeLimitExceeded,)
WITHHELD = "message withheld, it can quote data"


class WithheldStatementError(exc.StatementError):
    def with_traceback(self, traceback: TracebackType | None, /) -> Self:
        # SQLAlchemy raises this `from` the original; raising it here first leaves that behind.
        super().with_traceback(traceback)
        try:
            raise self
        except WithheldStatementError:
            self.__context__ = None
            raise


def withhold_data_from_errors(engine: Engine) -> None:
    event.listen(engine, "handle_error", _withhold_data, retval=True)


def _withhold_data(context: ExceptionContext) -> BaseException | None:
    error = context.original_exception
    wrapper = context.sqlalchemy_exception
    if wrapper is not None:
        wrapper.params = None
    if not isinstance(error, Exception) or isinstance(error, INTERRUPTIONS):
        return None
    if isinstance(error, psycopg.Error):
        _withhold_from_driver_error(error)
        if wrapper is not None:
            wrapper.args = (f"({_qualified_name(error)}) {error}",)
        return None
    # Its text and attributes are anyone's guess, so none of it is read or passed on.
    handled = _unlink(error)
    message = f"({_qualified_name(error)}) {WITHHELD}"
    if handled:
        message = f"{message} (raised while handling {handled})"
    return WithheldStatementError(message, context.statement, None, None)


def _qualified_name(error: BaseException) -> str:
    return f"{type(error).__module__}.{type(error).__name__}"


def _unlink(error: BaseException) -> str | None:
    cause, context = error.__cause__, error.__context__
    handled = context if cause is None else cause
    if isinstance(cause, Exception):
        error.__cause__ = None
    elif cause is not None:
        _unlink(cause)
    if isinstance(context, Exception):
        error.__context__ = None
    elif context is not None:
        _unlink(context)
    return type(handled).__name__ if isinstance(handled, Exception) else None


def _withhold_from_driver_error(error: psycopg.Error) -> None:
    withheld = f"{type(error).__name__} {WITHHELD}"
    diag = error.diag
    sqlstate = error.sqlstate
    if sqlstate is None:
        message = str(error) if isinstance(error, DRIVER_ERRORS_WITHOUT_DATA) else withheld
    else:
        safe = sqlstate.startswith(SQLSTATES_WITHOUT_DATA)
        message = diag.message_primary if safe and diag.message_primary else withheld
    names = {
        DiagnosticField.SCHEMA_NAME: ("schema", diag.schema_name),
        DiagnosticField.TABLE_NAME: ("table", diag.table_name),
        DiagnosticField.COLUMN_NAME: ("column", diag.column_name),
        DiagnosticField.DATATYPE_NAME: ("data type", diag.datatype_name),
        DiagnosticField.CONSTRAINT_NAME: ("constraint", diag.constraint_name),
    }
    described = [f"{label} {name}" for label, name in names.values() if name]
    if sqlstate is not None:
        described.insert(0, f"SQLSTATE {sqlstate}")
    if handled := _unlink(error):
        described.append(f"raised while handling {handled}")
    kept = {field: name for field, (_, name) in names.items()} | {
        DiagnosticField.SEVERITY: diag.severity,
        DiagnosticField.SEVERITY_NONLOCALIZED: diag.severity_nonlocalized,
        DiagnosticField.SQLSTATE: sqlstate,
        DiagnosticField.MESSAGE_PRIMARY: message,
    }
    info: dict[int, bytes | None] = {
        field: value.encode() for field, value in kept.items() if value is not None
    }
    vars(error).pop("__notes__", None)
    text = f"{message} ({', '.join(described)})" if described else message
    psycopg.Error.__init__(error, text, info=info)
