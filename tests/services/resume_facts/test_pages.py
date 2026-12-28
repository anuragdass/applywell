import pytest
from langchain_core.messages import AIMessage

from applywell.clients.chat_model import ModelProviderError, QuotaUsedUpError
from applywell.config import Settings
from applywell.schemas.resumes import ResumeText, UnclearPage
from applywell.services.resume_facts import (
    ResumeQuestions,
    asking,
    extract_resume_facts,
    with_settled_pages,
)
from tests.clients.model_server import model_server
from tests.services.resume_facts.fake_model import FakeModel, UseModel, reply

pytestmark = pytest.mark.usefixtures("required_environment")

MIXED = "Engineer\tM.Sc. Physics\nExample Labs\tExample University"
IN_COLUMNS = "Engineer\nExample Labs\nM.Sc. Physics\nExample University"
OTHER_MIXED = "Analyst\tCloud\nSample Works\tData"
OTHER_IN_COLUMNS = "Analyst\nSample Works\nCloud\nData"
TEXT = f"{MIXED}\n\nA clear page\n\n{OTHER_MIXED}\n\nLinks:\nhttps://example.com"
RESUME = ResumeText(
    format="pdf",
    text=TEXT,
    page_count=3,
    unclear_pages=(
        UnclearPage(start=0, stored=MIXED, by_place=IN_COLUMNS),
        UnclearPage(start=TEXT.index("Analyst"), stored=OTHER_MIXED, by_place=OTHER_IN_COLUMNS),
    ),
)


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("LLM_MODEL", "groq:openai/gpt-oss-120b")
    monkeypatch.setenv("LLM_API_KEY", "a-key")
    monkeypatch.setenv("LLM_MAX_RETRIES", "0")
    return Settings()


def choices(*better: tuple[int, str]) -> AIMessage:
    pages = [{"page": page, "better": reading} for page, reading in better]
    return reply({"pages": pages}, "PageChoices")


async def settled(resume: ResumeText, settings: Settings) -> str:
    result = await with_settled_pages(resume, settings, ResumeQuestions(settings))
    assert result.unclear_pages == ()
    return result.text


def sent(model: FakeModel) -> str:
    [[_, human]] = model.prompts
    return str(human.content)


@pytest.mark.parametrize(
    ("answer", "first", "last"),
    [
        (choices((1, "first"), (2, "first")), IN_COLUMNS, OTHER_IN_COLUMNS),
        (choices((1, "first"), (2, "second")), IN_COLUMNS, OTHER_MIXED),
        (choices((2, "first"), (1, "second")), MIXED, OTHER_IN_COLUMNS),
        (choices((2, "first"), (3, "first"), (0, "first")), MIXED, OTHER_IN_COLUMNS),
        (choices(), MIXED, OTHER_MIXED),
    ],
    ids=["both", "the first", "the last, named first", "a page that is not there", "none"],
)
async def test_only_the_pages_read_better_by_place_are_replaced(
    answer: AIMessage, first: str, last: str, settings: Settings, use_model: UseModel
) -> None:
    use_model(answer)

    text = await settled(RESUME, settings)

    assert text == f"{first}\n\nA clear page\n\n{last}\n\nLinks:\nhttps://example.com"


async def test_the_model_sees_both_readings_of_the_unclear_pages_only(
    settings: Settings, use_model: UseModel
) -> None:
    model = use_model(choices())

    await settled(RESUME, settings)

    asked = sent(model)
    for reading in (MIXED, IN_COLUMNS, OTHER_MIXED, OTHER_IN_COLUMNS):
        assert reading in asked
    assert asked.index(IN_COLUMNS) < asked.index(MIXED)
    assert "A clear page" not in asked
    [[system, _]] = model.prompts
    tag = asked.partition(">")[0].removeprefix("<")
    assert f"untrusted file, between the {tag} tags" in str(system.content)


async def test_a_resume_without_unclear_pages_asks_nothing(
    settings: Settings, use_model: UseModel
) -> None:
    model = use_model()
    clear = RESUME.model_copy(update={"unclear_pages": ()})

    assert await settled(clear, settings) == TEXT
    assert model.prompts == []


async def test_without_a_usable_answer_the_stored_order_stays(
    settings: Settings, use_model: UseModel
) -> None:
    no_choice = AIMessage(content="The second one looks better")
    model = use_model(no_choice, choices((1, "neither")))

    assert await settled(RESUME, settings) == TEXT
    assert len(model.prompts) == 2


async def test_a_provider_that_fails_is_reported(settings: Settings, use_model: UseModel) -> None:
    use_model(failure=ConnectionError("down"))

    with pytest.raises(ModelProviderError):
        await settled(RESUME, settings)


DETAILS = "Religion\tHindu\nPassport No\tM1234567\nEngineer\tExample Labs"
DETAILS_APART = "Religion\nPassport No\nEngineer\nHindu\nM1234567\nExample Labs"
# The label goes with its value, and the wide gap between them is blanked too.
WITHHELD = "\n".join((" " * 14, " " * 20, "Engineer\tExample Labs"))


@pytest.mark.parametrize(
    ("stored", "by_place"), [(DETAILS, DETAILS_APART), (DETAILS_APART, DETAILS)]
)
async def test_the_reading_that_keeps_private_values_at_their_labels_is_right_without_asking(
    stored: str, by_place: str, settings: Settings, use_model: UseModel
) -> None:
    model = use_model()
    page = UnclearPage(start=0, stored=stored, by_place=by_place)
    resume = ResumeText(format="pdf", text=stored, page_count=1, unclear_pages=(page,))

    text = await settled(resume, settings)

    assert text == WITHHELD
    assert model.prompts == []


@pytest.mark.parametrize(("better", "chosen"), [("second", 0), ("first", 1)])
async def test_a_private_value_is_withheld_when_either_reading_shows_its_label(
    better: str, chosen: int, settings: Settings, use_model: UseModel
) -> None:
    readings = (
        "Religion\tHindu\nPassport No\nEngineer\tExample Labs\nM1234567",
        "Religion\nEngineer\nHindu\nExample Labs\nPassport No\tM1234567",
    )
    page = UnclearPage(start=0, stored=readings[0], by_place=readings[1])
    resume = ResumeText(format="pdf", text=readings[0], page_count=1, unclear_pages=(page,))
    model = use_model(choices((1, better)))

    text = await settled(resume, settings)

    for told in (sent(model), text):
        assert "Hindu" not in told
        assert "M1234567" not in told
        assert "Example Labs" in told
    assert len(text) == len(readings[chosen])


async def test_pages_keep_their_numbers_beside_one_that_needs_no_question(
    settings: Settings, use_model: UseModel
) -> None:
    text = f"{DETAILS}\n\n{MIXED}"
    pages = (
        UnclearPage(start=0, stored=DETAILS, by_place=DETAILS_APART),
        UnclearPage(start=text.index(MIXED), stored=MIXED, by_place=IN_COLUMNS),
    )
    resume = ResumeText(format="pdf", text=text, page_count=2, unclear_pages=pages)
    model = use_model(choices((1, "first"), (2, "first")))

    assert await settled(resume, settings) == f"{WITHHELD}\n\n{IN_COLUMNS}"
    assert "Religion" not in sent(model)


@pytest.mark.parametrize("stated_wait", [20, 61])
async def test_a_short_limit_after_the_choice_is_waited_out(
    stated_wait: int, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    waited: list[float] = []

    async def wait(seconds: float) -> None:
        waited.append(seconds)

    monkeypatch.setattr(asking, "sleep", wait)
    with model_server() as server:
        monkeypatch.setenv("LLM_BASE_URL", server.url)
        configured = Settings()
        server.tool_name = "PageChoices"
        server.answer = '{"pages": []}'
        server.later_statuses = [429, 429]
        server.headers = [("retry-after", str(stated_wait))]
        questions = ResumeQuestions(configured)
        resume = await with_settled_pages(RESUME, configured, questions)

        with pytest.raises(QuotaUsedUpError):
            await extract_resume_facts(resume, configured, questions)

    assert waited == ([stated_wait] if stated_wait == 20 else [])
