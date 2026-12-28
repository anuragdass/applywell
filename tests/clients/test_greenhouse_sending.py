import json
from collections.abc import Mapping

import pytest
from playwright.async_api import Error, Page
from pydantic import JsonValue

from applywell.clients.greenhouse_page import GreenhousePage
from applywell.schemas.form_entries import EntryProblem, TextEntry
from applywell.schemas.submission_states import SendingOutcome, Stop
from tests.practice_form import Answer, PracticeForm

NAME: Mapping[str, JsonValue] = {
    "kind": "textField",
    "id": "first_name",
    "label": "First name",
    "required": True,
}
ASHA = TextEntry(question_id="first_name", text="Asha")


class Record:
    """Stands for the database: whether the application may leave, and how often it asked."""

    def __init__(self, *, allows: bool = True) -> None:
        self.allows = allows
        self.asked = 0

    async def begin(self) -> bool:
        self.asked += 1
        return self.allows


@pytest.fixture
def practice() -> PracticeForm:
    return PracticeForm([NAME])


async def filled(page: Page, practice: PracticeForm, *entries: TextEntry) -> GreenhousePage:
    await practice.serve(page.context)
    form = GreenhousePage(page, step_seconds=1, load_seconds=2)
    await form.open("acme", "42")
    await form.fill(entries)
    return form


async def test_an_application_is_recorded_and_then_sent(page: Page, practice: PracticeForm) -> None:
    form = await filled(page, practice, ASHA)

    async def begin() -> bool:
        assert practice.applications == []
        return True

    assert await form.send(begin) == "sent"
    [sent] = practice.applications
    assert json.loads(sent)["job_application"] == {"first_name": "Asha"}


async def test_nothing_leaves_when_it_may_not(page: Page, practice: PracticeForm) -> None:
    form = await filled(page, practice, ASHA)

    assert await form.send(Record(allows=False).begin) is None
    assert practice.applications == []


async def test_a_failure_to_record_it_keeps_it_from_leaving(
    page: Page, practice: PracticeForm
) -> None:
    form = await filled(page, practice, ASHA)

    async def begin() -> bool:
        raise ConnectionError

    with pytest.raises(ConnectionError):
        await form.send(begin)
    assert practice.applications == []


async def test_a_page_that_sends_twice_gets_through_once(
    page: Page, practice: PracticeForm
) -> None:
    practice.sends["times"] = 3
    form, record = await filled(page, practice, ASHA), Record()

    assert await form.send(record.begin) == "sent"
    await page.wait_for_url("**/confirmation*")
    assert (record.asked, len(practice.applications)) == (1, 1)


async def test_a_page_that_sends_by_itself_does_not_get_through(
    page: Page, practice: PracticeForm
) -> None:
    form = await filled(page, practice, ASHA)

    async with page.expect_event("requestfailed"):
        await page.locator("[id=first_name]").press("Enter")

    assert practice.applications == []
    assert await form.send(Record().begin) == "sent"
    assert len(practice.applications) == 1


async def test_what_the_page_misses_is_named_and_nothing_is_sent(
    page: Page, practice: PracticeForm
) -> None:
    form, record = await filled(page, practice), Record()

    assert await form.send(record.begin) == Stop(
        reason="page_differs",
        problems=(
            EntryProblem(question_id="first_name", obstacle="unanswered", asked="First name"),
        ),
    )
    assert (record.asked, practice.applications) == (0, [])


async def test_a_page_that_does_nothing_has_failed(page: Page, practice: PracticeForm) -> None:
    practice.sends["silent"] = True
    form, record = await filled(page, practice, ASHA), Record()

    assert await form.send(record.begin) == Stop(reason="page_failed")
    assert record.asked == 0


async def test_an_application_in_an_unknown_form_does_not_leave_unrecorded(
    page: Page, practice: PracticeForm
) -> None:
    practice.sends["unknown"] = True
    form, record = await filled(page, practice, ASHA), Record()

    assert await form.send(record.begin) == Stop(reason="page_failed")
    assert (record.asked, practice.applications) == (0, [])


async def test_a_button_that_waits_for_a_challenge_is_left_to_the_person(
    page: Page, practice: PracticeForm
) -> None:
    practice.sends["disabled"] = True
    form = await filled(page, practice, ASHA)

    assert await form.send(Record().begin) == Stop(reason="captcha")


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        (Answer(201, {"id": 7}), "sent"),
        (Answer(422, {"code": "captcha-failed"}), Stop(reason="captcha")),
        (Answer(422, {"code": "captcha-retry"}), Stop(reason="captcha")),
        (
            Answer(422, {"code": "captcha-failed", "security_code_recipient": "a@example.com"}),
            Stop(reason="security_code"),
        ),
        (
            Answer(422, {"code": "invalid-attributes", "message": "last_name, first_name"}),
            Stop(
                reason="answers_refused",
                problems=(
                    EntryProblem(
                        question_id="first_name", obstacle="not_taken", asked="First name"
                    ),
                ),
            ),
        ),
        (
            Answer(422, {"code": "invalid-attachment", "message": "Uploaded Resume is odd."}),
            Stop(reason="file_refused"),
        ),
        (Answer(422, {"code": "something-new"}), Stop(reason="refused")),
        (Answer(429, "Slow down"), Stop(reason="refused")),
        (Answer(500, "Sorry"), "unconfirmed"),
        (Answer(500, {"code": "captcha-retry"}), Stop(reason="captcha")),
        (None, "unconfirmed"),
    ],
)
async def test_the_outcome_is_what_the_employers_server_said(
    page: Page, practice: PracticeForm, answer: Answer | None, outcome: SendingOutcome | Stop
) -> None:
    practice.answer = answer
    form = await filled(page, practice, ASHA)

    assert await form.send(Record().begin) == outcome
    assert len(practice.applications) == 1


async def test_a_server_that_never_answers_leaves_it_unconfirmed(
    page: Page, practice: PracticeForm
) -> None:
    practice.answers = False
    form = await filled(page, practice, ASHA)

    assert await form.send(Record().begin) == "unconfirmed"
    assert len(practice.applications) == 1


async def test_these_tests_cannot_reach_a_real_employer(page: Page) -> None:
    with pytest.raises(Error, match="ERR_NAME_NOT_RESOLVED"):
        await page.goto("http://db:5432/")
