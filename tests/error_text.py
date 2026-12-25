import traceback

import psycopg
from psycopg.pq import DiagnosticField
from sqlalchemy import exc


def everything_said_by(error: BaseException) -> str:
    said = ["".join(traceback.format_exception(error))]
    pending: list[BaseException] = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        said += [str(current), repr(current), repr(current.args), repr(vars(current))]
        linked = [current.__cause__, current.__context__]
        if isinstance(current, psycopg.Error):
            said += [str(getattr(current.diag, field.name.lower())) for field in DiagnosticField]
            said += [repr(current.pgresult), repr(current.pgconn)]
        if isinstance(current, exc.StatementError):
            said += [str(current.statement), repr(current.params)]
            linked.append(current.orig)
        if isinstance(current, BaseExceptionGroup):
            linked += current.exceptions
        if isinstance(current, UnicodeEncodeError | UnicodeDecodeError | UnicodeTranslateError):
            said.append(repr(current.object))
        pending += [found for found in linked if found is not None]
    return "\n".join(said)


def assert_says_nothing_of(error: BaseException, private: str) -> None:
    assert private.lower() not in everything_said_by(error).lower()
