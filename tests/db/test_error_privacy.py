import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import UUID

import psycopg
import pytest
from celery.exceptions import SoftTimeLimitExceeded
from psycopg.adapt import Dumper
from pydantic import BaseModel, ValidationError
from sqlalchemy import Dialect, String, bindparam, exc, func, insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import TypeDecorator

from applywell.config import Settings
from applywell.db.connection import DATABASE_UNAVAILABLE, Database
from applywell.db.models import AccountRecord, JobBoardRecord, JobPostingRecord, ProfileFactRecord
from tests.conftest import TEST_APPLICATION_NAME, eventually
from tests.error_text import assert_says_nothing_of
from tests.tcp_link import TcpLink

PRIVATE = "secretsmith"
PRIVATE_EMAIL = f"{PRIVATE}@example.com"

type Write = Callable[[AsyncSession, UUID], Awaitable[object]]


type Refusal = Callable[[str], Exception]


class Number(BaseModel):
    number: int


class SlottedError(Exception):
    __slots__ = ("value",)

    def __init__(self, value: str) -> None:
        super().__init__()
        self.value = value


class SelfTellingError(Exception):
    def __init__(self, value: str) -> None:
        super().__init__()
        self.value = value

    def __str__(self) -> str:
        return f"cannot store {self.value}"


def chained(value: str) -> Exception:
    error = ValueError(f"cannot store {value}")
    error.__cause__ = KeyError(value)
    return error


def invalid(value: str) -> Exception:
    try:
        Number.model_validate({"number": value})
    except ValidationError as error:
        return error
    return AssertionError("the value passed validation")


def missing_file(value: str) -> Exception:
    return OSError(2, "no such file", value)


def grouped(value: str) -> Exception:
    return ExceptionGroup(value, [ValueError(value)])


class RefusingText(TypeDecorator[str]):
    impl = String
    cache_ok = True

    def __init__(self, refuse: Refusal) -> None:
        super().__init__()
        self.refuse = refuse

    def process_bind_param(self, value: str | None, dialect: Dialect) -> str | None:
        raise self.refuse(str(value))


class Unsendable:
    def __init__(self, refuse: Refusal) -> None:
        self.refuse = refuse


class RefusingDumper(Dumper):
    def dump(self, obj: object) -> bytes:
        assert isinstance(obj, Unsendable)
        raise obj.refuse(PRIVATE)


psycopg.adapters.register_dumper(Unsendable, RefusingDumper)


def interrupted(_: str) -> Exception:
    return SoftTimeLimitExceeded()


async def run(session: AsyncSession, statement: str, **values: object) -> None:
    await session.execute(text(statement), values)


async def add_the_email_twice(session: AsyncSession, _: UUID) -> None:
    for _attempt in range(2):
        await session.execute(insert(AccountRecord).values(email=PRIVATE_EMAIL))


async def flush_an_email_in_capitals(session: AsyncSession, _: UUID) -> None:
    session.add(AccountRecord(email=PRIVATE_EMAIL.upper()))
    await session.flush()


async def add_a_fact_from_nowhere(session: AsyncSession, account_id: UUID) -> None:
    await session.execute(
        insert(ProfileFactRecord).values(
            account_id=account_id,
            kind="full_name",
            value={"name": PRIVATE},
            source="nowhere",
            confirmed_at=func.now(),
        )
    )


async def add_a_fact_of_broken_json(session: AsyncSession, account_id: UUID) -> None:
    await run(
        session,
        "INSERT INTO profile_facts (account_id, kind, value, source, confirmed_at) "
        "VALUES (:account_id, 'full_name', CAST(:value AS jsonb), 'user', now())",
        account_id=account_id,
        value=f'{{"name": {PRIVATE}',
    )


async def flush_a_posting_without_a_title(session: AsyncSession, _: UUID) -> None:
    board = JobBoardRecord(platform="greenhouse", name="board")
    session.add(board)
    await session.flush()
    await session.execute(
        insert(JobPostingRecord).values(
            board_id=board.id,
            external_id="1",
            title=None,
            locations=[PRIVATE],
            description=PRIVATE,
            url=PRIVATE,
            first_seen_at=func.now(),
            last_seen_at=func.now(),
        )
    )


def asking(statement: str, value: str = PRIVATE) -> Write:
    async def write(session: AsyncSession, _: UUID) -> None:
        await run(session, statement, value=value)

    return write


def cast_to(type_name: str) -> Write:
    return asking(f"SELECT CAST(:value AS {type_name})")


async def send_a_nul(session: AsyncSession, _: UUID) -> None:
    await session.execute(insert(AccountRecord).values(email=f"{PRIVATE_EMAIL}\x00"))


async def send_a_lone_surrogate(session: AsyncSession, _: UUID) -> None:
    await session.execute(insert(AccountRecord).values(email=f"{PRIVATE_EMAIL}\ud800"))


def binding_to_a_type_that_raises(refuse: Refusal) -> Write:
    async def write(session: AsyncSession, _: UUID) -> None:
        await session.execute(select(bindparam("value", PRIVATE, type_=RefusingText(refuse))))

    return write


def sending_what_raises(refuse: Refusal) -> Write:
    async def write(session: AsyncSession, _: UUID) -> None:
        await run(session, "SELECT CAST(:value AS text)", value=Unsendable(refuse))

    return write


@pytest.mark.parametrize(
    ("write", "raised", "still_said"),
    [
        (add_the_email_twice, exc.IntegrityError, "uq_accounts_email"),
        (flush_an_email_in_capitals, exc.IntegrityError, "ck_accounts_email_normalised"),
        (add_a_fact_from_nowhere, exc.IntegrityError, "ck_profile_facts_known_source"),
        (add_a_fact_of_broken_json, exc.DataError, "SQLSTATE 22P02"),
        (flush_a_posting_without_a_title, exc.IntegrityError, 'column "title"'),
        (cast_to("uuid"), exc.DataError, "SQLSTATE 22P02"),
        (cast_to("integer"), exc.DataError, "InvalidTextRepresentation message withheld"),
        (cast_to("timestamptz"), exc.DataError, "SQLSTATE 22007"),
        (
            asking("SELECT to_tsquery(:value)", f"{PRIVATE} {PRIVATE}"),
            exc.ProgrammingError,
            "SQLSTATE 42601",
        ),
        (
            asking("SELECT CAST(:value AS tsquery)", PRIVATE * 300),
            exc.OperationalError,
            "SQLSTATE 54000",
        ),
        (
            asking("SELECT CAST(CAST(:value AS text) AS regclass)"),
            exc.ProgrammingError,
            "SQLSTATE 42P01",
        ),
        (
            asking("SELECT has_column_privilege('accounts', CAST(:value AS text), 'select')"),
            exc.ProgrammingError,
            "SQLSTATE 42703",
        ),
        (
            asking("SELECT CAST(CAST(:value AS text) AS regproc)"),
            exc.ProgrammingError,
            "SQLSTATE 42883",
        ),
        (asking("SELECT pg_read_file(:value)"), exc.OperationalError, "SQLSTATE 58P01"),
        (
            asking("SELECT pg_read_file(:value)", f"/root/{PRIVATE}"),
            exc.ProgrammingError,
            "SQLSTATE 42501",
        ),
        (send_a_nul, exc.DataError, "DataError message withheld"),
        (send_a_lone_surrogate, exc.StatementError, "UnicodeEncodeError) message withheld"),
        *(
            (write, exc.StatementError, f"{name}) message withheld")
            for write, name in [
                (binding_to_a_type_that_raises(chained), "ValueError"),
                (binding_to_a_type_that_raises(invalid), "ValidationError"),
                (binding_to_a_type_that_raises(missing_file), "FileNotFoundError"),
                (binding_to_a_type_that_raises(grouped), "ExceptionGroup"),
                (binding_to_a_type_that_raises(SlottedError), "SlottedError"),
                (binding_to_a_type_that_raises(SelfTellingError), "SelfTellingError"),
                (sending_what_raises(SelfTellingError), "SelfTellingError"),
            ]
        ),
    ],
)
async def test_a_refused_write_is_named_and_not_quoted(
    database: Database,
    account_id: UUID,
    write: Write,
    raised: type[Exception],
    still_said: str,
) -> None:
    with pytest.raises(raised) as failed:
        async with database.unit_of_work() as session:
            await write(session, account_id)

    assert still_said in f"{failed.value!r} {failed.value}"
    assert_says_nothing_of(failed.value, PRIVATE)


async def test_what_is_needed_to_find_the_fault_is_kept(database: Database) -> None:
    with pytest.raises(exc.IntegrityError) as failed:
        async with database.unit_of_work() as session:
            await add_the_email_twice(session, UUID(int=0))

    driver_error = failed.value.orig
    assert isinstance(driver_error, psycopg.errors.UniqueViolation)
    assert driver_error.sqlstate == driver_error.diag.sqlstate == "23505"
    assert driver_error.diag.constraint_name == "uq_accounts_email"
    assert driver_error.diag.table_name == "accounts"
    assert driver_error.diag.schema_name == "public"
    assert failed.value.statement is not None
    assert "INSERT INTO accounts" in str(failed.value)


@asynccontextmanager
async def a_new_table(database: Database, columns: str) -> AsyncGenerator[None]:
    async with database.unit_of_work() as session:
        await run(session, f"CREATE TABLE added_later ({columns})")
    try:
        yield
    finally:
        async with database.unit_of_work() as session:
            await run(session, "DROP TABLE added_later")


async def test_a_table_added_later_is_covered(database: Database) -> None:
    async with a_new_table(database, "note text PRIMARY KEY"):

        async def add_twice() -> None:
            async with database.unit_of_work() as session:
                for _attempt in range(2):
                    await run(session, "INSERT INTO added_later VALUES (:note)", note=PRIVATE)

        with pytest.raises(exc.IntegrityError, match="added_later_pkey") as failed:
            await add_twice()

    assert_says_nothing_of(failed.value, PRIVATE)


async def test_a_refusal_at_commit_is_not_quoted(database: Database) -> None:
    async with a_new_table(database, "note text UNIQUE DEFERRABLE INITIALLY DEFERRED"):
        written = False

        async def add_twice() -> None:
            nonlocal written
            async with database.unit_of_work() as session:
                for _attempt in range(2):
                    await run(session, "INSERT INTO added_later VALUES (:note)", note=PRIVATE)
                written = True

        with pytest.raises(exc.IntegrityError, match="added_later_note_key") as failed:
            await add_twice()

    assert written
    assert_says_nothing_of(failed.value, PRIVATE)


async def test_a_refusal_while_rows_are_fetched_is_not_quoted(database: Database) -> None:
    fetched: list[int] = []

    async def stream() -> None:
        async with database.unit_of_work() as session:
            rows = await session.stream_scalars(
                text(
                    "SELECT CASE WHEN n > 50 THEN CAST(:value || n AS integer) ELSE n END "
                    "FROM generate_series(1, 100) AS n"
                ),
                {"value": PRIVATE},
                execution_options={"yield_per": 10},
            )
            async for number in rows:
                fetched.append(number)

    with pytest.raises(exc.DataError) as failed:
        await stream()

    assert fetched
    assert_says_nothing_of(failed.value, PRIVATE)


async def test_a_refusal_in_a_savepoint_is_not_quoted_and_the_work_goes_on(
    database: Database, account_id: UUID
) -> None:
    async with database.unit_of_work() as session:
        with pytest.raises(exc.IntegrityError) as failed:
            async with session.begin_nested():
                await add_the_email_twice(session, account_id)
        assert await session.scalar(select(func.count()).select_from(AccountRecord)) == 1

    assert_says_nothing_of(failed.value, PRIVATE)


async def test_a_refusal_among_consistent_reads_is_not_quoted(database: Database) -> None:
    async def read() -> None:
        async with database.consistent_reads() as session:
            await cast_to("integer")(session, UUID(int=0))

    with pytest.raises(exc.DataError) as failed:
        await read()

    assert_says_nothing_of(failed.value, PRIVATE)


async def test_what_the_caller_was_handling_is_left_alone_and_not_carried_along(
    database: Database,
) -> None:
    handled = LookupError(PRIVATE)

    async def write_while_handling() -> None:
        try:
            raise handled
        except LookupError:
            async with database.unit_of_work() as session:
                await cast_to("integer")(session, UUID(int=0))

    with pytest.raises(exc.DataError) as failed:
        await write_while_handling()

    assert handled.args == (PRIVATE,)
    assert "raised while handling LookupError" in str(failed.value)
    assert_says_nothing_of(failed.value, PRIVATE)


@pytest.mark.parametrize(
    "write",
    [cast_to("integer"), binding_to_a_type_that_raises(chained)],
    ids=["refused by the database", "refused before it was sent"],
)
async def test_what_was_being_handled_further_back_is_not_carried_along(
    database: Database, write: Write
) -> None:
    async def write_while_handling() -> None:
        try:
            raise LookupError(PRIVATE)
        except LookupError:
            try:
                raise exc.NoResultFound("none")
            except exc.NoResultFound:
                async with database.unit_of_work() as session:
                    await write(session, UUID(int=0))

    with pytest.raises(exc.StatementError) as failed:
        await write_while_handling()

    assert_says_nothing_of(failed.value, PRIVATE)


@pytest.mark.parametrize(
    ("write", "raised"),
    [
        (sending_what_raises(interrupted), SoftTimeLimitExceeded),
        (binding_to_a_type_that_raises(interrupted), exc.StatementError),
    ],
    ids=["while sending", "while preparing"],
)
async def test_a_task_told_to_stop_is_told_so(
    database: Database, write: Write, raised: type[Exception]
) -> None:
    with pytest.raises(raised) as failed:
        async with database.unit_of_work() as session:
            await write(session, UUID(int=0))

    assert "SoftTimeLimitExceeded" in f"{failed.value!r} {failed.value}"
    assert_says_nothing_of(failed.value, PRIVATE)


async def test_a_connection_ended_by_the_server_is_an_outage_that_says_why(
    database: Database, settings: Settings
) -> None:
    probe = Database(settings, "applywell-privacy-tests", pool_size=1, max_overflow=0)

    async def sleep() -> None:
        async with probe.unit_of_work() as session:
            await run(session, "SELECT pg_sleep(30)")

    async def ended() -> bool:
        async with database.unit_of_work() as session:
            return bool(
                await session.scalar(
                    text(
                        "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
                        "WHERE application_name = 'applywell-privacy-tests' "
                        "AND datname = current_database() AND wait_event = 'PgSleep'"
                    )
                )
            )

    try:
        sleeping = asyncio.create_task(sleep())
        await eventually(ended)
        with pytest.raises(DATABASE_UNAVAILABLE) as failed:
            await sleeping
        await probe.ping()
    finally:
        await probe.dispose()

    assert isinstance(failed.value, exc.OperationalError)
    assert failed.value.connection_invalidated
    assert "terminating connection due to administrator command" in str(failed.value)


async def test_a_connection_cut_off_is_an_outage_that_says_why(
    database: Database, settings: Settings
) -> None:
    async with TcpLink(settings.postgres_host, settings.postgres_port) as link:
        through_link = settings.model_copy(
            update={"postgres_host": "127.0.0.1", "postgres_port": link.port}
        )
        probe = Database(through_link, TEST_APPLICATION_NAME, pool_size=1, max_overflow=0)
        try:
            await probe.ping()
            link.cut()
            with pytest.raises(DATABASE_UNAVAILABLE) as failed:
                await probe.ping()
        finally:
            await probe.dispose()

    assert isinstance(failed.value, exc.OperationalError)
    assert "connection" in str(failed.value.orig)
    assert "withheld" not in str(failed.value)


async def test_a_query_given_up_on_is_still_a_timeout(database: Database) -> None:
    async def sleep() -> None:
        async with asyncio.timeout(0.5), database.unit_of_work() as session:
            await run(session, "SELECT pg_sleep(30)")

    with pytest.raises(TimeoutError):
        await sleep()
