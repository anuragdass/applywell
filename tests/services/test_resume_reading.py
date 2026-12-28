import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from functools import partial
from itertools import product
from uuid import UUID

import httpx
import pytest
from langchain_core.messages import AIMessage
from pydantic import SecretStr
from sqlalchemy import func, update

from applywell.clients import chat_model
from applywell.clients.chat_model import (
    AccountLimitError,
    AiNotConfiguredError,
    AnswerDefaults,
    CandidateModel,
    InvalidModelAnswerError,
    ModelProviderError,
    NetworkFailure,
    QuotaUsedUpError,
    RefusedKeyError,
)
from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.models import ResumeRecord
from applywell.db.resumes import claim_resume_reading, remove_resume
from applywell.schemas.career import Certification, Education, Job, Language, Link, Skill
from applywell.schemas.llm import ModelChoice, Provider
from applywell.schemas.resume_facts import (
    CheckedResume,
    DroppedFact,
    DropReason,
    Evidence,
    FactPart,
    PartialDate,
)
from applywell.schemas.resumes import ResumeProblem, ResumeText
from applywell.schemas.stored_resumes import ReadingFailure, ResumeClaim
from applywell.services import resume_reading
from applywell.services.profile import (
    confirm_fact,
    read_confirmed_facts,
    read_facts_including_unconfirmed,
)
from applywell.services.resume_facts import (
    NoFactsFoundError,
    ResumeQuestions,
    ResumeTooLongError,
)
from applywell.services.resume_reading import (
    READING_PROBLEMS,
    read_claimed_resume,
    record_breakage,
    record_overrun,
)
from applywell.services.resume_text.errors import ResumeReaderError, ResumeTextError
from applywell.services.resume_text.reader import read_resume
from applywell.services.resumes import find_resume, keep_resume, read_resume_again
from tests.account_steps import held_connection_recorder
from tests.conftest import add_account, database_time, delete_account
from tests.services.checked_resumes import checked, skill
from tests.services.reading_samples import (
    ANSWER,
    FILES,
    ITEMS,
    assert_due_in,
    stored_reading,
    upload,
)
from tests.services.resume_facts.claims import entry, names
from tests.services.resume_facts.fake_model import FakeModel, UseModel, items_reply, reply
from tests.services.resume_text.files import Page, encrypted, lines_down, pdf

PROVIDER = Provider.GROQ


@pytest.fixture
def ai(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "llm_model": "groq:openai/gpt-oss-120b",
            "llm_api_key": SecretStr("a-key"),
            "llm_max_retries": 0,
        }
    )


async def claim(database: Database, resume_id: UUID) -> ResumeClaim:
    async with database.unit_of_work() as session:
        held = await claim_resume_reading(session, resume_id, 60)
    assert held is not None
    return held


async def read(database: Database, resume_id: UUID, settings: Settings) -> None:
    held = await claim(database, resume_id)
    await read_claimed_resume(held, database=database, settings=settings)


async def make_due(database: Database, resume_id: UUID) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            update(ResumeRecord)
            .where(ResumeRecord.id == resume_id)
            .values(next_reading_at=ResumeRecord.uploaded_at, leased_until=None)
        )


def fail_extraction(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    async def extract(
        resume: ResumeText, settings: Settings, questions: ResumeQuestions
    ) -> CheckedResume:
        raise error

    monkeypatch.setattr(resume_reading, "extract_resume_facts", extract)


def evidence_of(facts: CheckedResume) -> list[Evidence]:
    found = [fact.evidence for fact in (facts.full_name, facts.email) if fact]
    found += [skill.evidence for skill in facts.skills]
    for job in facts.experience:
        found += [job.evidence, *(position.evidence for position in job.positions)]
    return found


@pytest.mark.parametrize("kind", FILES)
async def test_a_stored_file_becomes_read_with_its_facts_and_the_text_behind_them(
    database: Database, account_id: UUID, ai: Settings, use_model: UseModel, kind: str
) -> None:
    model = use_model(reply(ANSWER), items_reply(*ITEMS))
    resume_id = await upload(database, account_id, kind)

    await read(database, resume_id, ai)

    stored = await stored_reading(database, resume_id)
    assert (stored.failure, stored.next_reading_at, stored.unfinished_claims) == (None, None, 0)
    assert stored.read_at is not None
    assert stored.facts is not None
    assert stored.extracted_text is not None
    assert [skill.value for skill in stored.facts.skills] == ["Pruning", "Grafting"]
    assert [job.employer for job in stored.facts.experience] == ["Orchard Works"]
    assert "1990" not in stored.extracted_text
    assert "1990" not in str(model.prompts)
    evidence = evidence_of(stored.facts)
    assert len(evidence) >= 5
    for piece in evidence:
        assert stored.extracted_text[piece.start : piece.end] == piece.text


CAREER_LINES = (
    "Asha Testperson",
    "Experience",
    "Gardener at Orchard Works",
    "2019 - 2022",
    "\u2022 Pruned the pear trees every winter",
    "Education",
    "Diploma, Hillside College, 2018",
    "Skills: Pruning, Grafting",
    "Certifications",
    "First Aid",
    "Languages",
    "Marathi",
    "linkedin.com/in/asha-invented",
)
CAREER_ANSWER: dict[str, object] = {
    "experience": [entry(3, 5, 3, employer="Orchard Works", title="Gardener", dates="2019 - 2022")],
    "education": [
        {"first_line": 7, "last_line": 7, "degree": "Diploma", "institution": "Hillside College"}
    ],
    "skills": [names(8, "Pruning", "Grafting")],
    "certifications": [names(10, "First Aid")],
    "languages": [names(12, "Marathi")],
    "links": [{"kind": "linkedin", "url": "linkedin.com/in/asha-invented", "line": 13}],
}


async def test_a_resume_that_is_read_leaves_its_facts_in_the_profile_unconfirmed(
    database: Database, account_id: UUID, ai: Settings, use_model: UseModel
) -> None:
    use_model(reply(CAREER_ANSWER), items_reply("Pruning", "Grafting"))
    content = pdf(Page(lines_down(50, 780, *CAREER_LINES)))
    kept = await keep_resume(account_id, "cv.pdf", content, database=database)

    await read(database, kept.id, ai)

    offered = sorted(
        await read_facts_including_unconfirmed(account_id, database=database),
        key=lambda fact: fact.id,
    )
    assert [fact.value for fact in offered] == [
        Job(
            employer="Orchard Works",
            title="Gardener",
            start=PartialDate(year=2019, month=None),
            end=PartialDate(year=2022, month=None),
            highlights=("Pruned the pear trees every winter",),
        ),
        Education(institution="Hillside College", degree="Diploma"),
        Skill(name="Pruning"),
        Skill(name="Grafting"),
        Certification(name="First Aid"),
        Language(name="Marathi"),
        Link(link_kind="linkedin", url="https://linkedin.com/in/asha-invented"),
    ]
    stored = await stored_reading(database, kept.id)
    assert stored.extracted_text is not None
    assert offered[0].evidence == "\n".join(CAREER_LINES[2:5])
    for fact in offered:
        assert fact.evidence is not None
        assert fact.evidence in stored.extracted_text
        assert (fact.source, fact.confirmed_at) == ("resume", None)
    assert await read_confirmed_facts(account_id, database=database) == ()


async def test_a_page_read_better_by_place_gives_the_facts_and_the_text_behind_them(
    database: Database, account_id: UUID, ai: Settings, use_model: UseModel
) -> None:
    work = lines_down(40, 740, "Gardener", "Orchard Works", "2019 - 2022", "Grew pears")
    study = lines_down(330, 740, "Diploma", "Hillside College", "2016 - 2018", "With honours")
    content = pdf(Page([line for row in zip(work, study, strict=True) for line in row]))
    chosen = reply({"pages": [{"page": 1, "better": "first"}]}, "PageChoices")
    job = entry(1, 4, 2, employer="Orchard Works", title="Gardener", dates="2019 - 2022")
    model = use_model(chosen, reply({"experience": [job]}))
    kept = await keep_resume(account_id, "cv.pdf", content, database=database)

    await read(database, kept.id, ai)

    stored = await stored_reading(database, kept.id)
    in_columns = "\n".join(line.text for line in (*work, *study))
    assert stored.extracted_text == in_columns
    assert stored.facts is not None
    [found] = stored.facts.experience
    [position] = found.positions
    assert (found.employer, position.title) == ("Orchard Works", "Gardener")
    assert len(model.prompts) == 2


async def test_a_fact_that_does_not_fit_is_counted_in_the_reading_and_the_rest_are_kept(
    database: Database, account_id: UUID, ai: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    unread = DroppedFact(part=FactPart.SKILL, reason=DropReason.LIST_NOT_READ)
    resume = checked(skills=(skill("Pruning"), skill("s" * 101))).model_copy(
        update={"dropped": (unread,)}
    )

    async def extract(
        text: ResumeText, settings: Settings, questions: ResumeQuestions
    ) -> CheckedResume:
        return resume

    monkeypatch.setattr(resume_reading, "extract_resume_facts", extract)
    resume_id = await upload(database, account_id)

    await read(database, resume_id, ai)

    [kept] = await read_facts_including_unconfirmed(account_id, database=database)
    assert kept.value == Skill(name="Pruning")
    stored = await stored_reading(database, resume_id)
    assert stored.facts is not None
    assert stored.facts.dropped == (
        unread,
        DroppedFact(part=FactPart.SKILL, reason=DropReason.DOES_NOT_FIT_THE_PROFILE),
    )


async def test_a_fact_that_is_confirmed_is_not_offered_by_the_next_file(
    database: Database, account_id: UUID, ai: Settings, use_model: UseModel
) -> None:
    use_model(reply(ANSWER), items_reply(*ITEMS), reply(ANSWER), items_reply(*ITEMS))
    await read(database, await upload(database, account_id, "pdf"), ai)
    offered = await read_facts_including_unconfirmed(account_id, database=database)
    pruning = next(fact for fact in offered if fact.value == Skill(name="Pruning"))
    confirmed = await confirm_fact(account_id, pruning.id, database=database)

    await read(database, await upload(database, account_id, "docx"), ai)

    found = await read_facts_including_unconfirmed(account_id, database=database)
    assert [fact.id for fact in found if fact.value == pruning.value] == [confirmed.id]
    again = [fact for fact in found if fact.value == Skill(name="Grafting")]
    assert [fact.confirmed_at for fact in again] == [None]


async def test_statements_about_pay_or_visas_are_not_in_the_saved_text(
    database: Database,
    account_id: UUID,
    ai: Settings,
    use_model: UseModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def parsed(data: bytes) -> ResumeText:
        text = "Asha Testperson\nRequires visa sponsorship\nSkills: Pruning"
        return ResumeText(format="pdf", text=text, page_count=1)

    monkeypatch.setattr(resume_reading, "read_resume", parsed)
    answer: dict[str, object] = {"skills": [{"first_line": 3, "last_line": 3}]}
    use_model(reply(answer), items_reply("Pruning"))
    resume_id = await upload(database, account_id)

    await read(database, resume_id, ai)

    stored = await stored_reading(database, resume_id)
    assert stored.facts is not None
    assert stored.extracted_text is not None
    assert "sponsorship" not in stored.extracted_text
    [skill] = stored.facts.skills
    assert stored.extracted_text[skill.evidence.start : skill.evidence.end] == "Skills: Pruning"


async def assert_final(
    database: Database, resume_id: UUID, failure: ResumeProblem | ReadingFailure
) -> None:
    stored = await stored_reading(database, resume_id)
    assert (stored.failure, stored.next_reading_at) == (failure, None)
    assert (stored.unfinished_claims, stored.leased_until, stored.read_at) == (0, None, None)


async def test_a_file_that_cannot_be_opened_is_final_at_once(
    database: Database, account_id: UUID, ai: Settings
) -> None:
    content = encrypted(FILES["pdf"], "secret", "owner")
    kept = await keep_resume(account_id, "cv.pdf", content, database=database)

    with pytest.raises(ResumeTextError):
        await read(database, kept.id, ai)

    await assert_final(database, kept.id, ResumeProblem.ENCRYPTED)


async def test_a_resume_too_long_for_the_ai_is_final(
    database: Database, account_id: UUID, ai: Settings, use_model: UseModel
) -> None:
    model = use_model()
    resume_id = await upload(database, account_id)

    with pytest.raises(ResumeTooLongError):
        await read(database, resume_id, ai.model_copy(update={"resume_facts_max_bytes": 40}))

    await assert_final(database, resume_id, ReadingFailure.TOO_LONG_FOR_AI)
    assert model.prompts == []


async def test_an_answer_without_a_provable_fact_is_final(
    database: Database, account_id: UUID, ai: Settings, use_model: UseModel
) -> None:
    use_model(reply({}))
    resume_id = await upload(database, account_id)

    with pytest.raises(NoFactsFoundError):
        await read(database, resume_id, ai)

    await assert_final(database, resume_id, ReadingFailure.NO_FACTS_FOUND)


async def test_without_an_ai_the_resume_waits_and_no_attempt_is_spent(
    database: Database, account_id: UUID, settings: Settings
) -> None:
    resume_id = await upload(database, account_id)

    since = await database_time(database)
    with pytest.raises(AiNotConfiguredError):
        await read(database, resume_id, settings.model_copy(update={"llm_model": None}))

    await assert_due_in(database, resume_id, 60, attempts_spent=0, since=since)


@pytest.mark.parametrize(
    "limit",
    [
        (QuotaUsedUpError(PROVIDER, "RateLimitError", 429, 3600), 3600),
        (QuotaUsedUpError(PROVIDER, "RateLimitError", 429, None), 60),
        (QuotaUsedUpError(PROVIDER, "RateLimitError", 429, 0), 60),
        (AccountLimitError(PROVIDER, "APIStatusError", 402), 60),
    ],
    ids=["stated wait", "no stated wait", "stated wait of nothing", "no credit"],
)
async def test_a_used_up_limit_makes_the_resume_wait(
    database: Database,
    account_id: UUID,
    ai: Settings,
    monkeypatch: pytest.MonkeyPatch,
    limit: tuple[Exception, float],
) -> None:
    error, wait = limit
    fail_extraction(monkeypatch, error)
    resume_id = await upload(database, account_id)

    since = await database_time(database)
    with pytest.raises(type(error)):
        await read(database, resume_id, ai)

    await assert_due_in(database, resume_id, wait, attempts_spent=0, since=since)


async def asked_ago(database: Database, resume_id: UUID, age: timedelta) -> UUID:
    """As if uploaded and asked to be read that long ago; the id it then has."""
    async with database.unit_of_work() as session:
        aged_id = await session.scalar(
            update(ResumeRecord)
            .where(ResumeRecord.id == resume_id)
            .values(
                id=func.uuidv7(-age),
                uploaded_at=func.now() - age,
                next_reading_at=func.now() - age,
            )
            .returning(ResumeRecord.id)
        )
    assert isinstance(aged_id, UUID)
    return aged_id


AGES_AND_WAITS = (
    (timedelta(), 60),
    (timedelta(minutes=10), 600),
    (timedelta(days=7), 3600),
)
UNSPENT_FAILURES = (
    QuotaUsedUpError(PROVIDER, "RateLimitError", 429, 0),
    ModelProviderError(PROVIDER, "InternalServerError", 503, None),
)


@pytest.mark.parametrize(
    "case",
    list(product(UNSPENT_FAILURES, AGES_AND_WAITS)),
    ids=lambda case: f"{case[0].cause} after {case[1][0]}",
)
async def test_a_wait_grows_while_a_reading_stays_pending_up_to_the_wait_setting(
    database: Database,
    account_id: UUID,
    ai: Settings,
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[ModelProviderError, tuple[timedelta, int]],
) -> None:
    error, (age, wait) = case
    fail_extraction(monkeypatch, error)
    resume_id = await upload(database, account_id)
    resume_id = await asked_ago(database, resume_id, age)

    since = await database_time(database)
    with pytest.raises(type(error)):
        await read(database, resume_id, ai)

    await assert_due_in(database, resume_id, wait, attempts_spent=0, since=since)


async def test_an_old_upload_asked_to_be_read_again_waits_like_a_fresh_one(
    database: Database, account_id: UUID, ai: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    fail_extraction(monkeypatch, NoFactsFoundError(dropped=(), instructions_found=False))
    old_id = await asked_ago(database, await upload(database, account_id), timedelta(days=7))
    with pytest.raises(NoFactsFoundError):
        await read(database, old_id, ai)
    seen = await find_resume(account_id, database=database)
    assert seen is not None
    await read_resume_again(account_id, seen.id, seen.uploaded_at, database=database)
    again = await find_resume(account_id, database=database)
    assert again is not None
    fail_extraction(monkeypatch, QuotaUsedUpError(PROVIDER, "RateLimitError", 429, 0))

    since = await database_time(database)
    with pytest.raises(QuotaUsedUpError):
        await read(database, again.id, ai)

    await assert_due_in(database, again.id, 60, attempts_spent=0, since=since)
    assert (await stored_reading(database, again.id)).asked_at > seen.uploaded_at


class RateLimited(Exception):
    status_code = 429
    response = httpx.Response(429, headers={"retry-after": "0"})


async def test_a_quota_met_on_the_way_to_an_unusable_fallback_answer_does_not_loop(
    database: Database, account_id: UUID, ai: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    cut_off = AIMessage(content="", response_metadata={"finish_reason": "length"})
    models = {
        "openai/gpt-oss-120b": FakeModel(messages=iter([]), failure=RateLimited()),
        "openai/gpt-oss-20b": FakeModel(messages=iter([cut_off])),
    }

    def build(settings: Settings, choice: ModelChoice, defaults: AnswerDefaults) -> CandidateModel:
        return CandidateModel(models[choice.name], Provider.GROQ)

    monkeypatch.setattr(chat_model, "build_chat_model", build)
    fallback = {"llm_fallback_model": "groq:openai/gpt-oss-20b", "llm_fallback_api_key": "a-key"}
    resume_id = await upload(database, account_id)

    since = await database_time(database)
    with pytest.raises(QuotaUsedUpError):
        await read(database, resume_id, ai.model_copy(update=fallback))

    assert len(models["openai/gpt-oss-20b"].prompts) == 1
    await assert_due_in(database, resume_id, 60, attempts_spent=0, since=since)


async def test_waiting_for_a_quota_ten_times_spends_no_attempt(
    database: Database, account_id: UUID, ai: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    fail_extraction(monkeypatch, QuotaUsedUpError(PROVIDER, "RateLimitError", 429, 60))
    resume_id = await upload(database, account_id)

    for _ in range(10):
        held = await claim(database, resume_id)
        assert held.attempt == 1
        since = await database_time(database)
        with pytest.raises(QuotaUsedUpError):
            await read_claimed_resume(held, database=database, settings=ai)
        await assert_due_in(database, resume_id, 60, attempts_spent=0, since=since)
        await make_due(database, resume_id)


async def test_many_resumes_waiting_for_one_quota_do_not_all_come_back_at_once(
    database: Database, account_id: UUID, ai: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    fail_extraction(monkeypatch, QuotaUsedUpError(PROVIDER, "RateLimitError", 429, 36_000))
    resume_id = await upload(database, account_id)
    delays: set[int] = set()

    for _ in range(5):
        with pytest.raises(QuotaUsedUpError):
            await read(database, resume_id, ai)
        stored = await stored_reading(database, resume_id)
        assert stored.seconds_until_due is not None
        delays.add(round(stored.seconds_until_due))
        await make_due(database, resume_id)

    assert len(delays) > 1


@pytest.mark.parametrize(
    "error",
    [
        ModelProviderError(PROVIDER, "APIConnectionError", None, NetworkFailure.UNREACHABLE),
        ModelProviderError(PROVIDER, "APITimeoutError", None, NetworkFailure.TIMED_OUT),
        ModelProviderError(PROVIDER, "APIStatusError", 408, None),
        ModelProviderError(PROVIDER, "InternalServerError", 500, None),
        ModelProviderError(PROVIDER, "InternalServerError", 503, None),
        ModelProviderError(PROVIDER, "OverloadedError", 529, None),
        ModelProviderError(PROVIDER, "AuthenticationError", 401, None),
        ModelProviderError(PROVIDER, "PermissionDeniedError", 403, None),
        ModelProviderError(PROVIDER, "NotFoundError", 404, None),
        RefusedKeyError(Provider.GOOGLE_GENAI, "ClientError", 400, None),
    ],
    ids=lambda error: error.cause,
)
async def test_an_outage_or_a_wrong_setting_makes_the_resume_wait_however_often(
    database: Database,
    account_id: UUID,
    ai: Settings,
    monkeypatch: pytest.MonkeyPatch,
    error: ModelProviderError,
) -> None:
    fail_extraction(monkeypatch, error)
    resume_id = await upload(database, account_id)

    for _ in range(ai.resume_reading_max_attempts + 1):
        since = await database_time(database)
        with pytest.raises(ModelProviderError):
            await read(database, resume_id, ai)
        await assert_due_in(database, resume_id, 60, attempts_spent=0, since=since)
        await make_due(database, resume_id)


@pytest.mark.parametrize(
    "error",
    [
        ModelProviderError(PROVIDER, "BadRequestError", 400, None),
        ModelProviderError(PROVIDER, "APIStatusError", 413, None),
        ModelProviderError(PROVIDER, "UnprocessableEntityError", 422, None),
        ModelProviderError(PROVIDER, "RateLimitError", 429, None),
        ModelProviderError(PROVIDER, "ConflictError", 409, None),
        ModelProviderError(PROVIDER, "APIError", 200, None),
        ModelProviderError(PROVIDER, "IndexError", None, None),
        InvalidModelAnswerError("no complete answer"),
    ],
    ids=["400", "413", "422", "over capacity", "409", "error in a 200", "unforeseen", "answer"],
)
async def test_what_the_resume_may_have_caused_is_tried_again_and_then_given_up(
    database: Database,
    account_id: UUID,
    ai: Settings,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    fail_extraction(monkeypatch, error)
    resume_id = await upload(database, account_id)

    for attempt, delay in ((1, 60), (2, 120)):
        since = await database_time(database)
        with pytest.raises(type(error)):
            await read(database, resume_id, ai)
        await assert_due_in(database, resume_id, delay, attempts_spent=attempt, since=since)
        await make_due(database, resume_id)
    with pytest.raises(type(error)):
        await read(database, resume_id, ai)

    await assert_final(database, resume_id, ReadingFailure.AI_UNUSABLE)


async def test_the_growing_delay_stops_at_the_wait_setting(
    database: Database, account_id: UUID, ai: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    fail_extraction(monkeypatch, InvalidModelAnswerError("no complete answer"))
    settings = ai.model_copy(
        update={"resume_reading_retry_seconds": 600, "resume_reading_wait_seconds": 700}
    )
    resume_id = await upload(database, account_id)

    for _ in range(2):
        await make_due(database, resume_id)
        since = await database_time(database)
        with pytest.raises(InvalidModelAnswerError):
            await read(database, resume_id, settings)

    await assert_due_in(database, resume_id, 700, attempts_spent=2, since=since)


async def test_a_file_that_took_too_long_gets_other_tries_before_it_is_final(
    database: Database, account_id: UUID, ai: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def too_slow(data: bytes) -> ResumeText:
        raise ResumeTextError(ResumeProblem.TOOK_TOO_LONG)

    monkeypatch.setattr(resume_reading, "read_resume", too_slow)
    resume_id = await upload(database, account_id)

    since = await database_time(database)
    with pytest.raises(ResumeTextError):
        await read(database, resume_id, ai)
    await assert_due_in(database, resume_id, 60, attempts_spent=1, since=since)
    for _ in range(2):
        await make_due(database, resume_id)
        with pytest.raises(ResumeTextError):
            await read(database, resume_id, ai)

    await assert_final(database, resume_id, ResumeProblem.TOOK_TOO_LONG)


@pytest.mark.parametrize(
    ("record", "failure"),
    [
        (record_overrun, ReadingFailure.READING_TIMED_OUT),
        (record_breakage, ReadingFailure.INTERNAL_ERROR),
    ],
    ids=["overrun", "breakage"],
)
async def test_a_run_that_was_cut_off_or_broke_spends_an_attempt_and_ends_with_its_reason(
    database: Database,
    account_id: UUID,
    ai: Settings,
    record: Callable[..., Awaitable[None]],
    failure: ReadingFailure,
) -> None:
    resume_id = await upload(database, account_id)

    since = await database_time(database)
    await record(await claim(database, resume_id), database=database, settings=ai)
    await assert_due_in(database, resume_id, 60, attempts_spent=1, since=since)
    for _ in range(2):
        await make_due(database, resume_id)
        await record(await claim(database, resume_id), database=database, settings=ai)

    await assert_final(database, resume_id, failure)


async def test_a_run_stopped_between_the_two_model_calls_keeps_nothing_and_is_tried_again(
    database: Database, account_id: UUID, ai: Settings, use_model: UseModel
) -> None:
    resume_id = await upload(database, account_id)
    since = await database_time(database)
    held = await claim(database, resume_id)
    asked: list[None] = []

    async def stop_at_the_second_call(deadline: asyncio.Timeout) -> None:
        asked.append(None)
        if len(asked) == 2:
            deadline.reschedule(asyncio.get_running_loop().time())
            await asyncio.sleep(60)

    async def read_until_stopped() -> None:
        async with asyncio.timeout(None) as deadline:
            meanwhile = partial(stop_at_the_second_call, deadline)
            use_model(reply(ANSWER), items_reply(*ITEMS), meanwhile=meanwhile)
            await read_claimed_resume(held, database=database, settings=ai)

    with pytest.raises(TimeoutError):
        await read_until_stopped()
    await record_overrun(held, database=database, settings=ai)

    assert len(asked) == 2
    await assert_due_in(database, resume_id, 60, attempts_spent=1, since=since)
    stored = await stored_reading(database, resume_id)
    assert (stored.facts, stored.extracted_text, stored.read_at) == (None, None, None)


async def test_a_fault_of_our_reader_is_left_for_the_task_to_record(
    database: Database, account_id: UUID, ai: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(data: bytes) -> ResumeText:
        raise ResumeReaderError("invalid reply")

    monkeypatch.setattr(resume_reading, "read_resume", broken)
    resume_id = await upload(database, account_id)

    with pytest.raises(ResumeReaderError) as raised:
        await read(database, resume_id, ai)

    assert not isinstance(raised.value, READING_PROBLEMS)


async def test_text_that_cannot_be_stored_is_a_recorded_outcome(
    database: Database,
    account_id: UUID,
    ai: Settings,
    use_model: UseModel,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def parsed(data: bytes) -> ResumeText:
        return ResumeText(format="pdf", text="Skills: Pruning\n\x00", page_count=1)

    monkeypatch.setattr(resume_reading, "read_resume", parsed)
    answer: dict[str, object] = {"skills": [{"first_line": 1, "last_line": 1}]}
    use_model(reply(answer), items_reply("Pruning"))
    resume_id = await upload(database, account_id)

    with pytest.raises(ResumeTextError):
        await read(database, resume_id, ai)

    await assert_final(database, resume_id, ResumeProblem.DAMAGED)


@pytest.mark.parametrize("change", ["newer file", "resume removed", "account deleted", "reclaimed"])
async def test_a_result_that_nobody_holds_the_claim_for_is_thrown_away(
    database: Database,
    ai: Settings,
    use_model: UseModel,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    account_id = await add_account(database)

    async def meanwhile() -> None:
        match change:
            case "newer file":
                await upload(database, account_id, "docx")
            case "resume removed":
                async with database.unit_of_work() as session:
                    await remove_resume(session, account_id, resume_id)
            case "account deleted":
                await delete_account(database, account_id)
            case _:
                await make_due(database, resume_id)
                await claim(database, resume_id)

    async def parsed_after_the_change(data: bytes) -> ResumeText:
        resume = await read_resume(data)
        await meanwhile()
        return resume

    monkeypatch.setattr(resume_reading, "read_resume", parsed_after_the_change)
    use_model(reply(ANSWER), items_reply(*ITEMS))
    resume_id = await upload(database, account_id)

    await read(database, resume_id, ai)

    if change == "reclaimed":
        stored = await stored_reading(database, resume_id)
        assert (stored.read_at, stored.unfinished_claims) == (None, 2)
        assert stored.leased_until is not None


async def test_a_resume_gone_before_its_file_was_loaded_is_left_alone(
    database: Database, account_id: UUID, ai: Settings
) -> None:
    resume_id = await upload(database, account_id)
    held = await claim(database, resume_id)
    await delete_account(database, account_id)

    await read_claimed_resume(held, database=database, settings=ai)


async def test_no_connection_is_held_while_the_file_is_parsed_or_the_model_is_asked(
    database: Database, account_id: UUID, ai: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    held, record = held_connection_recorder(database)

    async def parse(data: bytes) -> ResumeText:
        record("parse")
        await asyncio.sleep(0)
        return ResumeText(format="pdf", text="Pruning", page_count=1)

    async def extract(
        resume: ResumeText, settings: Settings, questions: ResumeQuestions
    ) -> CheckedResume:
        record("model")
        raise AiNotConfiguredError("none")

    monkeypatch.setattr(resume_reading, "read_resume", parse)
    monkeypatch.setattr(resume_reading, "extract_resume_facts", extract)
    resume_id = await upload(database, account_id)

    with pytest.raises(AiNotConfiguredError):
        await read(database, resume_id, ai)

    assert held == [("parse", 0), ("model", 0)]
