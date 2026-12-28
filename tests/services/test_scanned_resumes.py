from base64 import b64decode
from io import BytesIO
from uuid import UUID

import pytest
from langchain_core.messages import AIMessage
from PIL import Image
from pydantic import SecretStr

from applywell.clients import chat_model
from applywell.clients.chat_model import AnswerDefaults, CandidateModel, QuotaUsedUpError
from applywell.config import Settings
from applywell.db.connection import Database
from applywell.schemas.llm import ModelChoice, Provider
from applywell.schemas.resumes import ResumeLimits, ResumeProblem
from applywell.schemas.scans import ScanToRead
from applywell.schemas.stored_resumes import ReadAgainOutcome, ReadingFailure, ResumeState
from applywell.services.career_facts import read_career_facts
from applywell.services.resume_facts import NoFactsFoundError, TooManyPagesToCopyError
from applywell.services.resume_reading import read_claimed_resume
from applywell.services.resume_text import ResumeTextError, picture_resume
from applywell.services.resumes import find_resume, keep_resume
from applywell.services.scan_permissions import (
    OtherRecipientError,
    allow_and_read_scan,
    allow_scans,
    find_scan_reading,
    forbid_scans,
)
from tests.conftest import add_account
from tests.db.test_resume_facts import claim
from tests.services.reading_samples import (
    ANSWER,
    FILES,
    ITEMS,
    LINES,
    StoredReading,
    stored_reading,
)
from tests.services.resume_facts.fake_model import FakeModel, items_reply, reply
from tests.services.resume_text.files import docx, encrypted, scan

READER = "reader"
VISION = "sees-pictures"


@pytest.fixture
def ai(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "llm_model": f"groq:{READER}",
            "llm_api_key": SecretStr("a-key"),
            "llm_vision_model": f"google_genai:{VISION}",
            "llm_vision_api_key": SecretStr("another-key"),
            "llm_max_retries": 0,
        }
    )


def copied(*lines: str) -> AIMessage:
    return reply({"lines": list(lines)}, "PageCopy")


class Models:
    """One fake for each configured model, so that who was sent what can be told apart."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *pages: AIMessage) -> None:
        self.vision = FakeModel(messages=iter(pages))
        self.reader = FakeModel(messages=iter((reply(ANSWER), items_reply(*ITEMS))))
        monkeypatch.setattr(chat_model, "build_chat_model", self._build)

    def _build(
        self, settings: Settings, choice: ModelChoice, defaults: AnswerDefaults
    ) -> CandidateModel:
        return CandidateModel(
            {VISION: self.vision, READER: self.reader}[choice.name], Provider.GROQ
        )


def pictures_sent(model: FakeModel) -> list[bytes]:
    found = []
    for _, human in model.prompts:
        assert isinstance(human.content, list)
        [picture, _] = human.content
        assert isinstance(picture, dict)
        assert (picture["type"], picture["mime_type"]) == ("image", "image/jpeg")
        found.append(b64decode(picture["base64"]))
    return found


async def read_scan(
    database: Database, account_id: UUID, settings: Settings, content: bytes
) -> StoredReading:
    kept = await keep_resume(account_id, "scan.pdf", content, database=database)
    held = await claim(database, kept.id)
    await read_claimed_resume(held, database=database, settings=settings)
    return await stored_reading(database, kept.id)


async def allow(database: Database, account_id: UUID, settings: Settings) -> None:
    await allow_scans(account_id, "Google", database=database, settings=settings)


async def test_every_page_becomes_a_picture_of_a_readable_size() -> None:
    pictures = await picture_resume(scan("Asha Testperson", "Gardener"))

    assert len(pictures.pages) == 2
    for page in pictures.pages:
        with Image.open(BytesIO(page)) as picture:
            assert (picture.format, picture.mode) == ("JPEG", "L")
            assert 1990 <= max(picture.size) <= 2010
            darkest, _ = picture.getextrema()
            assert isinstance(darkest, int)
            assert darkest < 100
    assert "pages" not in repr(pictures)


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        (scan("one", "two", "three"), ResumeProblem.TOO_MANY_PAGES),
        (encrypted(FILES["pdf"], "secret", "owner"), ResumeProblem.ENCRYPTED),
        (b"%PDF-1.7 broken", ResumeProblem.DAMAGED),
        (FILES["docx"], ResumeProblem.DAMAGED),
    ],
    ids=["too long", "encrypted", "broken", "a Word file"],
)
async def test_what_has_no_pages_to_picture_is_refused(
    content: bytes, problem: ResumeProblem
) -> None:
    with pytest.raises(ResumeTextError) as refusal:
        await picture_resume(content, ResumeLimits(max_pages=2))

    assert refusal.value.problem is problem


async def test_an_allowed_scan_is_copied_by_the_vision_model_and_read_as_any_resume(
    database: Database, account_id: UUID, ai: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    models = Models(monkeypatch, copied(*LINES[:4]), copied(*LINES[4:]))
    await allow(database, account_id, ai)

    stored = await read_scan(database, account_id, ai, scan("one", "two"))

    assert stored.failure is None
    assert stored.facts is not None
    assert stored.facts.from_pictures
    assert stored.facts.experience
    first, second = pictures_sent(models.vision)
    assert first != second
    assert "Asha Testperson" in str(models.reader.prompts)
    # The picture showed it; the model that reads the facts still does not get it.
    assert "12/03/1990" not in str(models.reader.prompts) + (stored.extracted_text or "")
    assert (await read_career_facts(account_id, database=database)).from_pictures


async def test_without_a_yes_no_picture_is_sent(
    database: Database, account_id: UUID, ai: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    models = Models(monkeypatch)
    await allow(database, await add_account(database, "other@example.com"), ai)

    with pytest.raises(ResumeTextError):
        await read_scan(database, account_id, ai, scan("one"))

    summary = await find_resume(account_id, database=database)
    assert summary is not None
    assert summary.failure is ResumeProblem.NO_TEXT
    assert summary.is_scan
    assert models.vision.prompts == models.reader.prompts == []


@pytest.mark.parametrize("change", ["taken back", "another recipient", "no vision model"])
async def test_a_yes_that_no_longer_holds_sends_nothing(
    database: Database,
    account_id: UUID,
    ai: Settings,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    models = Models(monkeypatch)
    await allow(database, account_id, ai)
    if change == "taken back":
        await forbid_scans(account_id, database=database)
    elif change == "another recipient":
        ai = ai.model_copy(update={"llm_vision_base_url": "https://elsewhere.example.com"})
    else:
        ai = ai.model_copy(update={"llm_vision_model": None, "llm_vision_api_key": None})

    with pytest.raises(ResumeTextError):
        await read_scan(database, account_id, ai, scan("one"))

    assert models.vision.prompts == []


async def test_a_resume_with_text_is_never_sent_as_a_picture(
    database: Database, account_id: UUID, ai: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    models = Models(monkeypatch)
    await allow(database, account_id, ai)

    stored = await read_scan(database, account_id, ai, FILES["pdf"])

    assert stored.facts is not None
    assert not stored.facts.from_pictures
    assert models.vision.prompts == []


async def test_a_word_file_without_text_stays_unreadable(
    database: Database, account_id: UUID, ai: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    Models(monkeypatch)
    await allow(database, account_id, ai)

    with pytest.raises(ResumeTextError):
        await read_scan(database, account_id, ai, docx(""))

    summary = await find_resume(account_id, database=database)
    assert summary is not None
    assert (summary.failure, summary.is_scan) == (ResumeProblem.NO_TEXT, False)


async def test_a_scan_with_too_many_pages_is_refused_before_anything_is_sent(
    database: Database, account_id: UUID, ai: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    models = Models(monkeypatch)
    await allow(database, account_id, ai)
    ai = ai.model_copy(update={"resume_picture_max_pages": 1})

    with pytest.raises(TooManyPagesToCopyError):
        await read_scan(database, account_id, ai, scan("one", "two"))

    summary = await find_resume(account_id, database=database)
    assert summary is not None
    assert summary.failure is ReadingFailure.TOO_LONG_FOR_AI
    assert models.vision.prompts == []


async def test_pictures_without_words_are_a_failure_that_can_be_tried_again(
    database: Database, account_id: UUID, ai: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    models = Models(monkeypatch, copied(" ", ""))
    await allow(database, account_id, ai)

    with pytest.raises(NoFactsFoundError):
        await read_scan(database, account_id, ai, scan("one"))

    summary = await find_resume(account_id, database=database)
    assert summary is not None
    assert summary.failure is ReadingFailure.NO_FACTS_FOUND
    assert summary.can_be_read_again
    assert models.reader.prompts == []


async def test_a_used_up_quota_of_the_vision_model_makes_the_scan_wait(
    database: Database, account_id: UUID, ai: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    models = Models(monkeypatch)
    models.vision.failure = QuotaUsedUpError(Provider.GROQ, "RateLimitError", 429, 90)
    await allow(database, account_id, ai)
    kept = await keep_resume(account_id, "scan.pdf", scan("one"), database=database)
    held = await claim(database, kept.id)

    with pytest.raises(QuotaUsedUpError):
        await read_claimed_resume(held, database=database, settings=ai)

    stored = await stored_reading(database, kept.id)
    assert (stored.failure, stored.unfinished_claims) == (None, 0)
    assert stored.seconds_until_due is not None
    assert stored.seconds_until_due > 60


async def test_allowing_a_failed_scan_queues_it_again(
    database: Database, account_id: UUID, ai: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    Models(monkeypatch)
    with pytest.raises(ResumeTextError):
        await read_scan(database, account_id, ai, scan("one"))
    failed = await find_resume(account_id, database=database)
    assert failed is not None
    asked = ScanToRead(resume_id=failed.id, uploaded_at=failed.uploaded_at, recipient="Google")

    outcome = await allow_and_read_scan(account_id, asked, database=database, settings=ai)

    queued = await find_resume(account_id, database=database)
    assert outcome is ReadAgainOutcome.QUEUED
    assert queued is not None
    assert (queued.state, queued.id != failed.id) == (ResumeState.WAITING, True)
    reading = await find_scan_reading(account_id, database=database, settings=ai)
    assert reading is not None
    assert reading.allowed


async def test_a_yes_to_a_recipient_that_is_no_longer_the_one_is_refused(
    database: Database, account_id: UUID, ai: Settings
) -> None:
    with pytest.raises(OtherRecipientError):
        await allow_scans(account_id, "Groq", database=database, settings=ai)

    reading = await find_scan_reading(account_id, database=database, settings=ai)
    assert reading is not None
    assert (reading.recipient, reading.allowed) == ("Google", False)


async def test_a_yes_to_a_new_recipient_takes_the_place_of_the_old_one(
    database: Database, account_id: UUID, ai: Settings
) -> None:
    await allow(database, account_id, ai)
    moved = ai.model_copy(update={"llm_vision_base_url": "https://elsewhere.example.com/v1"})
    before = await find_scan_reading(account_id, database=database, settings=moved)
    await allow_scans(account_id, "elsewhere.example.com", database=database, settings=moved)
    after = await find_scan_reading(account_id, database=database, settings=moved)
    old = await find_scan_reading(account_id, database=database, settings=ai)

    assert before is not None
    assert after is not None
    assert old is not None
    assert (before.allowed, after.allowed, old.allowed) == (False, True, False)


async def test_nothing_is_offered_without_a_vision_model(
    database: Database, account_id: UUID, settings: Settings
) -> None:
    assert await find_scan_reading(account_id, database=database, settings=settings) is None
