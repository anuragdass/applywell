import hashlib
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.resumes import (
    claim_resume_reading,
    find_resume_summary,
    load_resume_file,
    wait_to_read_resume,
)
from applywell.schemas.resumes import ResumeLimits, ResumeProblem
from applywell.schemas.stored_resumes import (
    ReadingFailure,
    ReadingWait,
    ResumeClaim,
    ResumeFile,
    ResumeState,
    ResumeSummary,
)
from applywell.services import resumes as resume_service
from applywell.services.resume_text.errors import ResumeTextError
from applywell.services.resume_text.formats import (
    OLE_ENCRYPTED_STREAM,
    OLE_SIGNATURE,
    PDF_SIGNATURE_WINDOW,
    recognise_format,
)
from applywell.services.resumes import (
    give_up_if_interrupted,
    keep_resume,
    retry_failed_resume_reading,
)
from tests.account_steps import held_connection_recorder
from tests.services.resume_text.files import docx, paragraph, pdf

LIMITS = ResumeLimits(max_bytes=64)
ATTEMPTS = 2


@pytest.fixture
def two_attempts(settings: Settings) -> Settings:
    return settings.model_copy(update={"resume_reading_max_attempts": ATTEMPTS})


async def stored(database: Database, account_id: UUID) -> ResumeSummary | None:
    async with database.unit_of_work() as session:
        return await find_resume_summary(session, account_id)


async def stored_file(database: Database, account_id: UUID) -> ResumeFile | None:
    async with database.unit_of_work() as session:
        return await load_resume_file(session, account_id)


async def wait(database: Database, claim: ResumeClaim) -> None:
    async with database.unit_of_work() as session:
        assert await wait_to_read_resume(session, claim, ReadingWait())


async def claimed(database: Database, resume_id: UUID) -> ResumeClaim:
    async with database.unit_of_work() as session:
        claim = await claim_resume_reading(session, resume_id, 0)
    assert claim is not None
    return claim


@pytest.mark.parametrize(
    ("content", "file_name", "kind"),
    [
        (pdf(), "letter.docx", "pdf"),
        (docx(paragraph("Gardener")), "letter.pdf", "docx"),
    ],
    ids=["pdf", "docx"],
)
async def test_the_kind_comes_from_the_content_and_the_file_is_kept_as_it_is(
    database: Database, account_id: UUID, content: bytes, file_name: str, kind: str
) -> None:
    kept = await keep_resume(account_id, file_name, content, database=database)

    assert (kept.file_name, kept.format, kept.size_bytes) == (file_name, kind, len(content))
    file = await stored_file(database, account_id)
    assert file is not None
    assert (file.file_name, file.format, file.content) == (file_name, kind, content)


async def test_a_file_is_not_parsed_when_it_is_kept(database: Database, account_id: UUID) -> None:
    kept = await keep_resume(account_id, "cv.pdf", b"%PDF-not really", database=database)

    assert kept.state is ResumeState.WAITING


async def test_a_file_at_the_size_limit_is_kept(database: Database, account_id: UUID) -> None:
    kept = await keep_resume(
        account_id, "cv.pdf", b"%PDF-".ljust(64), database=database, limits=LIMITS
    )

    assert kept.size_bytes == LIMITS.max_bytes


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        (b"", ResumeProblem.DAMAGED),
        (b"%PDF-".ljust(65), ResumeProblem.TOO_LARGE),
        (b"Jane Doe, gardener", ResumeProblem.UNSUPPORTED_TYPE),
        (OLE_SIGNATURE, ResumeProblem.LEGACY_WORD),
        (OLE_SIGNATURE + OLE_ENCRYPTED_STREAM, ResumeProblem.ENCRYPTED),
    ],
    ids=["empty", "too large", "text", "old Word", "encrypted Word"],
)
async def test_a_file_that_cannot_be_a_resume_is_refused_and_the_earlier_one_stays(
    database: Database, account_id: UUID, content: bytes, problem: ResumeProblem
) -> None:
    earlier = await keep_resume(account_id, "cv.pdf", b"%PDF-", database=database, limits=LIMITS)

    with pytest.raises(ResumeTextError) as refused:
        await keep_resume(account_id, "cv.pdf", content, database=database, limits=LIMITS)

    assert refused.value.problem is problem
    assert await stored(database, account_id) == earlier


async def test_the_default_limit_is_that_of_the_reader(
    database: Database, account_id: UUID
) -> None:
    content = b"%PDF-".ljust(ResumeLimits().max_bytes + 1)

    with pytest.raises(ResumeTextError) as refused:
        await keep_resume(account_id, "cv.pdf", content, database=database)

    assert refused.value.problem is ResumeProblem.TOO_LARGE


async def test_the_same_content_again_is_recognised(database: Database, account_id: UUID) -> None:
    first = await keep_resume(account_id, "cv.pdf", pdf(), database=database)

    again = await keep_resume(account_id, "cv.pdf", pdf(), database=database)

    assert again == first


async def test_a_reading_is_given_up_only_after_the_last_allowed_attempt(
    database: Database, account_id: UUID, two_attempts: Settings
) -> None:
    kept = await keep_resume(account_id, "cv.pdf", pdf(), database=database)
    for _ in range(ATTEMPTS):
        claim = await claimed(database, kept.id)
        assert not await give_up_if_interrupted(claim, database=database, settings=two_attempts)

    claim = await claimed(database, kept.id)
    assert await give_up_if_interrupted(claim, database=database, settings=two_attempts)

    found = await stored(database, account_id)
    assert found is not None
    assert found.failure is ReadingFailure.INTERRUPTED_TOO_OFTEN


async def test_a_retry_waits_until_the_attempts_are_used_up(
    database: Database, account_id: UUID, two_attempts: Settings
) -> None:
    kept = await keep_resume(account_id, "cv.pdf", pdf(), database=database)

    async def retry(claim: ResumeClaim) -> ResumeSummary:
        await retry_failed_resume_reading(
            claim,
            ReadingFailure.AI_UNUSABLE,
            0,
            database=database,
            settings=two_attempts,
        )
        found = await stored(database, account_id)
        assert found is not None
        return found

    assert (await retry(await claimed(database, kept.id))).state is ResumeState.WAITING
    final = await retry(await claimed(database, kept.id))

    assert (final.state, final.failure) == (ResumeState.FAILED, ReadingFailure.AI_UNUSABLE)


async def test_any_number_of_waits_never_ends_the_reading(
    database: Database, account_id: UUID, two_attempts: Settings
) -> None:
    kept = await keep_resume(account_id, "cv.pdf", pdf(), database=database)

    for _ in range(ATTEMPTS * 5):
        claim = await claimed(database, kept.id)
        assert claim.attempt == 1
        assert not await give_up_if_interrupted(claim, database=database, settings=two_attempts)
        await wait(database, claim)

    found = await stored(database, account_id)
    assert found is not None
    assert (found.state, found.failure) == (ResumeState.WAITING, None)


async def test_waits_between_interruptions_do_not_hide_them(
    database: Database, account_id: UUID, two_attempts: Settings
) -> None:
    kept = await keep_resume(account_id, "cv.pdf", pdf(), database=database)
    for _ in range(ATTEMPTS):
        await claimed(database, kept.id)
        await wait(database, await claimed(database, kept.id))

    claim = await claimed(database, kept.id)

    assert await give_up_if_interrupted(claim, database=database, settings=two_attempts)


async def test_waits_between_retries_do_not_add_attempts(
    database: Database, account_id: UUID, two_attempts: Settings
) -> None:
    kept = await keep_resume(account_id, "cv.pdf", pdf(), database=database)

    async def retry() -> None:
        await wait(database, await claimed(database, kept.id))
        await retry_failed_resume_reading(
            await claimed(database, kept.id),
            ReadingFailure.AI_UNUSABLE,
            0,
            database=database,
            settings=two_attempts,
        )

    await retry()
    found = await stored(database, account_id)
    assert found is not None
    assert found.state is ResumeState.WAITING
    await retry()

    found = await stored(database, account_id)
    assert found is not None
    assert found.failure is ReadingFailure.AI_UNUSABLE


async def test_no_connection_is_held_while_the_file_is_hashed(
    database: Database, account_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    held, record = held_connection_recorder(database)
    unit_of_work = database.unit_of_work

    @asynccontextmanager
    async def connected_unit_of_work() -> AsyncGenerator[AsyncSession]:
        async with unit_of_work() as session:
            # A session takes its connection at the first statement; an open one must count.
            await session.connection()
            yield session

    def watched_sha256(data: bytes) -> hashlib._Hash:
        record("sha256")
        return hashlib.sha256(data)

    monkeypatch.setattr(database, "unit_of_work", connected_unit_of_work)
    monkeypatch.setattr(resume_service, "hashlib", SimpleNamespace(sha256=watched_sha256))

    await keep_resume(account_id, "cv.pdf", pdf(), database=database)

    assert held == [("sha256", 0)]


@pytest.mark.parametrize(
    ("offset", "recognised"),
    [(PDF_SIGNATURE_WINDOW - 5, True), (PDF_SIGNATURE_WINDOW - 4, False), (4096, False)],
)
def test_a_pdf_signature_counts_only_near_the_start(offset: int, recognised: bool) -> None:
    content = b" " * offset + b"%PDF-"

    if recognised:
        assert recognise_format(content) == "pdf"
        return
    with pytest.raises(ResumeTextError) as refused:
        recognise_format(content)
    assert refused.value.problem is ResumeProblem.UNSUPPORTED_TYPE
