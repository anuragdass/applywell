import asyncio
import os
import sys

from alembic import command
from alembic.config import Config
from sqlalchemy import delete, text

from applywell.db.connection import Database
from applywell.db.given_answers import list_given_answers
from applywell.db.models import AccountRecord
from applywell.schemas.profile import SKIPPABLE_KINDS
from tests.conftest import ROOT, add_account

# The last revision in which every account shared the agent state and the events.
SHARED_STATE_REVISION = "bd24539338ec"
# The last revision without work eligibility answers.
BEFORE_ELIGIBILITY_REVISION = "bcd98a5c5385"
# The last revision without resumes.
BEFORE_RESUMES_REVISION = "5cd4e6fae7a0"
# The last revision without the words of job titles and company names.
BEFORE_WORDS_REVISION = "75eca0c76254"
# The last revision without the places of job postings.
BEFORE_PLACES_REVISION = "d99cd0bca2cf"
BEFORE_EXPERIENCE_REVISION = "965050480faa"
BEFORE_CORRECTIONS_REVISION = "31c39760a55d"
BEFORE_SEARCH_REVISION = "05b45a2e632b"
BEFORE_END_DATES_REVISION = "0c281d5580bb"


async def test_models_and_migrations_agree(migrated: None) -> None:
    await asyncio.to_thread(command.check, Config(ROOT / "alembic.ini"))


async def test_migrations_can_be_undone_and_applied_again(database: Database) -> None:
    config = Config(ROOT / "alembic.ini")

    await asyncio.to_thread(command.downgrade, config, "base")
    await asyncio.to_thread(command.upgrade, config, "head")

    await asyncio.to_thread(command.check, config)


async def test_a_database_with_shared_rows_can_be_upgraded_and_downgraded(
    database: Database,
) -> None:
    config = Config(ROOT / "alembic.ini")
    await asyncio.to_thread(command.downgrade, config, SHARED_STATE_REVISION)
    try:
        async with database.unit_of_work() as session:
            await session.execute(text("INSERT INTO agent_state (id, paused) VALUES (1, true)"))
            await session.execute(
                text("INSERT INTO events (kind, payload) VALUES ('agent_state_changed', '{}')")
            )

        await asyncio.to_thread(command.upgrade, config, "head")
        await asyncio.to_thread(command.check, config)
        await add_account(database)
        await asyncio.to_thread(command.downgrade, config, SHARED_STATE_REVISION)
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")


async def test_a_database_that_holds_facts_can_be_upgraded(database: Database) -> None:
    config = Config(ROOT / "alembic.ini")
    await asyncio.to_thread(command.downgrade, config, BEFORE_ELIGIBILITY_REVISION)
    try:
        account_id = await add_account(database)
        async with database.unit_of_work() as session:
            await session.execute(
                text(
                    "INSERT INTO profile_facts "
                    "(account_id, kind, value, source, evidence, confirmed_at) VALUES "
                    "(:account_id, 'full_name', '{}', 'resume', 'quote', NULL), "
                    "(:account_id, 'phone', '{}', 'user', NULL, now())"
                ),
                {"account_id": account_id},
            )

        await asyncio.to_thread(command.upgrade, config, "head")

        await asyncio.to_thread(command.check, config)
        async with database.unit_of_work() as session:
            assert await session.scalar(text("SELECT count(*) FROM profile_facts")) == 2
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")


async def test_resumes_come_and_go_beside_the_rows_already_there(database: Database) -> None:
    config = Config(ROOT / "alembic.ini")
    await asyncio.to_thread(command.downgrade, config, BEFORE_RESUMES_REVISION)
    try:
        account_id = await add_account(database)
        async with database.unit_of_work() as session:
            await session.execute(
                text("INSERT INTO skipped_questions (account_id, kind) VALUES (:id, :kind)"),
                {"id": account_id, "kind": SKIPPABLE_KINDS[0]},
            )

        await asyncio.to_thread(command.upgrade, config, "head")
        await asyncio.to_thread(command.check, config)
        await asyncio.to_thread(command.downgrade, config, BEFORE_RESUMES_REVISION)

        async with database.unit_of_work() as session:
            assert await session.scalar(text("SELECT count(*) FROM skipped_questions")) == 1
            assert await session.scalar(text("SELECT to_regclass('resumes')")) is None
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")


async def test_postings_stored_before_places_were_read_are_unclear(database: Database) -> None:
    config = Config(ROOT / "alembic.ini")
    await asyncio.to_thread(command.downgrade, config, BEFORE_PLACES_REVISION)
    try:
        async with database.unit_of_work() as session:
            await session.execute(
                text(
                    "WITH board AS (INSERT INTO job_boards (platform, name) "
                    "VALUES ('ashby', 'example-orchard') RETURNING id) "
                    "INSERT INTO job_postings (board_id, external_id, title, locations, "
                    "description, url, first_seen_at, last_seen_at) SELECT id, '1', 'Gardener', "
                    "'{Berlin}', '', 'https://jobs.example.com/1', now(), now() FROM board"
                )
            )

        await asyncio.to_thread(command.upgrade, config, "head")

        await asyncio.to_thread(command.check, config)
        async with database.unit_of_work() as session:
            row = await session.execute(text("SELECT markets, has_unplaced_text FROM job_postings"))
            assert row.one() == ([], True)
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")


async def test_postings_stored_before_years_were_read_claim_nothing(database: Database) -> None:
    config = Config(ROOT / "alembic.ini")
    await asyncio.to_thread(command.downgrade, config, BEFORE_EXPERIENCE_REVISION)
    try:
        async with database.unit_of_work() as session:
            await session.execute(
                text(
                    "WITH board AS (INSERT INTO job_boards (platform, name) "
                    "VALUES ('ashby', 'example-orchard') RETURNING id) "
                    "INSERT INTO job_postings (board_id, external_id, title, locations, "
                    "description, url, first_seen_at, last_seen_at) SELECT id, '1', 'Gardener', "
                    "'{}', '5 years of experience.', 'https://jobs.example.com/1', now(), now() "
                    "FROM board"
                )
            )

        await asyncio.to_thread(command.upgrade, config, "head")

        await asyncio.to_thread(command.check, config)
        async with database.unit_of_work() as session:
            row = await session.execute(
                text(
                    "SELECT experience_state, experience_minimum_years, experience_evidence "
                    "FROM job_postings"
                )
            )
            assert row.one() == ("unread", None, None)
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")


async def test_postings_already_stored_can_be_matched_right_after_the_upgrade(
    database: Database,
) -> None:
    config = Config(ROOT / "alembic.ini")
    await asyncio.to_thread(command.downgrade, config, BEFORE_WORDS_REVISION)
    try:
        async with database.unit_of_work() as session:
            await session.execute(
                text(
                    "WITH board AS (INSERT INTO job_boards (platform, name, company) "
                    "VALUES ('ashby', 'example-orchard', 'Example Orchard, Inc.') RETURNING id) "
                    "INSERT INTO job_postings (board_id, external_id, title, locations, "
                    "description, url, first_seen_at, last_seen_at) SELECT id, '1', "
                    "'Head Gardeners', '{Pune}', '', 'https://jobs.example.com/1', now(), now() "
                    "FROM board"
                )
            )

        await asyncio.to_thread(command.upgrade, config, "head")

        async with database.unit_of_work() as session:
            row = await session.execute(
                text(
                    "SELECT title_words, job_boards.company_key, job_postings.company_key "
                    "FROM job_postings JOIN job_boards ON job_boards.id = board_id"
                )
            )
            assert row.one() == (["head", "gardener"], "example orchard", None)
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")


async def test_facts_stored_before_corrections_were_remembered_stay_valid(
    database: Database,
) -> None:
    config = Config(ROOT / "alembic.ini")
    await asyncio.to_thread(command.downgrade, config, BEFORE_CORRECTIONS_REVISION)
    try:
        account_id = await add_account(database)
        async with database.unit_of_work() as session:
            await session.execute(
                text(
                    "INSERT INTO profile_facts "
                    "(account_id, kind, value, source, evidence, confirmed_at) VALUES "
                    "(:account_id, 'skill', '{}', 'resume', 'quote', NULL), "
                    "(:account_id, 'skill', '{}', 'user', NULL, now())"
                ),
                {"account_id": account_id},
            )

        await asyncio.to_thread(command.upgrade, config, "head")

        await asyncio.to_thread(command.check, config)
        async with database.unit_of_work() as session:
            empty = "SELECT count(*) FROM profile_facts WHERE former_values = '[]'"
            assert await session.scalar(text(empty)) == 2
            await session.execute(
                text("UPDATE profile_facts SET former_values = '[{}]' WHERE source = 'user'")
            )
        await asyncio.to_thread(command.downgrade, config, BEFORE_CORRECTIONS_REVISION)
        async with database.unit_of_work() as session:
            assert await session.scalar(text("SELECT count(*) FROM profile_facts")) == 2
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")


async def test_postings_already_stored_can_be_searched_right_after_the_upgrade(
    database: Database,
) -> None:
    config = Config(ROOT / "alembic.ini")
    await asyncio.to_thread(command.downgrade, config, BEFORE_SEARCH_REVISION)
    try:
        async with database.unit_of_work() as session:
            await session.execute(
                text(
                    "WITH board AS (INSERT INTO job_boards (platform, name) "
                    "VALUES ('ashby', 'example-orchard') RETURNING id) "
                    "INSERT INTO job_postings (board_id, external_id, title, locations, "
                    "description, url, first_seen_at, last_seen_at) SELECT id, '1', "
                    "'Gardener', '{Pune}', 'Patient care.', 'https://jobs.example.com/1', "
                    "now(), now() FROM board"
                )
            )

        await asyncio.to_thread(command.upgrade, config, "head")

        async with database.unit_of_work() as session:
            found = await session.scalar(
                text(
                    "SELECT count(*) FROM job_postings "
                    "WHERE search_vector @@ phraseto_tsquery('simple', 'patient care')"
                )
            )
            assert found == 1
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")


async def test_answers_kept_before_they_had_an_end_date_are_asked_for_again(
    database: Database,
) -> None:
    config = Config(ROOT / "alembic.ini")
    await asyncio.to_thread(command.downgrade, config, BEFORE_END_DATES_REVISION)
    try:
        account_id = await add_account(database)
        async with database.unit_of_work() as session:
            await session.execute(
                text(
                    "INSERT INTO given_answers (account_id, question_key, label, value) "
                    "VALUES (:account_id, 'key', 'Pronouns', '{}')"
                ),
                {"account_id": account_id},
            )

        await asyncio.to_thread(command.upgrade, config, "head")

        async with database.unit_of_work() as session:
            assert await list_given_answers(session, account_id) == ()
        await asyncio.to_thread(command.downgrade, config, BEFORE_END_DATES_REVISION)
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")


async def test_a_migration_the_stored_rows_refuse_does_not_quote_them(database: Database) -> None:
    config = Config(ROOT / "alembic.ini")
    await asyncio.to_thread(command.downgrade, config, BEFORE_ELIGIBILITY_REVISION)
    try:
        account_id = await add_account(database)
        async with database.unit_of_work() as session:
            for _ in range(2):
                await session.execute(
                    text(
                        "INSERT INTO profile_facts "
                        "(account_id, kind, value, source, confirmed_at) "
                        "VALUES (:account_id, 'work_eligibility_india', '{}', 'user', now())"
                    ),
                    {"account_id": account_id},
                )

        returncode, output = await upgrade_in_a_process()

        assert returncode != 0
        assert "uq_profile_facts_one_work_eligibility_india" in output
        assert str(account_id) not in output
    finally:
        # The rows the index refuses have to go before the schema can be restored.
        async with database.unit_of_work() as session:
            await session.execute(delete(AccountRecord))
        await asyncio.to_thread(command.upgrade, config, "head")


async def upgrade_in_a_process(**environment: str) -> tuple[int | None, str]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "alembic",
        "upgrade",
        "head",
        cwd=ROOT,
        env=os.environ | environment,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        async with asyncio.timeout(10):
            output, _ = await process.communicate()
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    return process.returncode, output.decode()


async def test_a_migration_gives_up_on_a_locked_table(database: Database) -> None:
    async with database.unit_of_work() as session:
        await session.execute(text("LOCK TABLE alembic_version IN ACCESS EXCLUSIVE MODE"))
        returncode, output = await upgrade_in_a_process(DB_MIGRATION_LOCK_TIMEOUT_SECONDS="1")

    assert returncode != 0
    assert "lock timeout" in output
