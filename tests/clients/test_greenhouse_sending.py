import asyncio
import json
from collections.abc import Mapping

import pytest
from playwright.async_api import Error, Page
from pydantic import JsonValue

from applywell.clients.greenhouse_page import GreenhousePage
from applywell.schemas.form_entries import EntryProblem, TextEntry
from applywell.schemas.submission_states import SendingOutcome, Stop
from tests.conftest import eventually
from tests.practice_form import ACME, SUBMIT_ADDRESS, Answer, PracticeForm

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
    await form.open(ACME, "42")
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


async def test_a_page_that_does_nothing_is_reported_as_that(
    page: Page, practice: PracticeForm
) -> None:
    practice.sends["silent"] = True
    form, record = await filled(page, practice, ASHA), Record()

    assert await form.send(record.begin) == Stop(reason="no_reaction")
    assert record.asked == 0


async def test_an_application_in_an_unknown_form_does_not_leave_unrecorded(
    page: Page, practice: PracticeForm
) -> None:
    practice.sends["unknown"] = True
    form, record = await filled(page, practice, ASHA), Record()

    assert await form.send(record.begin) == Stop(reason="no_reaction")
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
    with pytest.raises(Error, match=r"ERR_NAME_NOT_RESOLVED|CouldntConnect"):
        await page.goto(SUBMIT_ADDRESS)


class Person:
    """Presses the button themselves, and leaves when they want to."""

    def __init__(self, page: Page, form: GreenhousePage, record: Record) -> None:
        self.page = page
        self.left = asyncio.Event()
        self.reopened = 0
        self.can_reopen = True
        self.result = asyncio.ensure_future(
            form.follow_the_person(record.begin, self._reopen, self.left)
        )

    async def _reopen(self) -> bool:
        self.reopened += 1
        return self.can_reopen

    async def press(self) -> None:
        await self.page.locator("[type=submit]").click(no_wait_after=True)

    async def outcome(self) -> SendingOutcome | Stop | None:
        async with asyncio.timeout(5):
            return await self.result

    async def has_been_refused(self, times: int) -> None:
        async def reached() -> bool:
            return self.reopened == times

        await eventually(reached, 5)


async def test_the_person_sends_it_with_the_code_that_the_page_asks_for(
    page: Page, practice: PracticeForm
) -> None:
    form, record = await filled(page, practice, ASHA), Record()
    person = Person(page, form, record)
    practice.answer = Answer(
        422, {"code": "captcha-failed", "security_code_recipient": "asha@example.org"}
    )
    await person.press()
    await person.has_been_refused(1)
    await page.locator("#security-input-0").wait_for()
    await page.keyboard.type("AB12CD34")
    practice.answer = Answer()
    await person.press()

    assert await person.outcome() == "sent"
    assert record.asked == 2
    sent = json.loads(practice.applications[1])["job_application"]
    assert "".join(sent[f"security-input-{number}"] for number in range(8)) == "AB12CD34"


async def test_every_press_of_the_person_is_recorded_first(
    page: Page, practice: PracticeForm
) -> None:
    form, record = await filled(page, practice, ASHA), Record(allows=False)
    person = Person(page, form, record)
    await person.press()

    assert await person.outcome() is None
    assert (record.asked, practice.applications) == (1, [])


async def test_nothing_goes_through_once_the_person_has_left(
    page: Page, practice: PracticeForm
) -> None:
    form, record = await filled(page, practice, ASHA), Record()
    person = Person(page, form, record)
    person.left.set()

    assert await person.outcome() is None
    await person.press()
    await asyncio.sleep(0.3)
    assert (record.asked, practice.applications) == (0, [])


async def test_what_was_on_its_way_when_the_person_left_is_waited_for(
    page: Page, practice: PracticeForm
) -> None:
    form = await filled(page, practice, ASHA)
    person = Person(page, form, Record())

    async def leave() -> None:
        person.left.set()
        await asyncio.sleep(0.3)

    practice.before_answering = leave
    await person.press()

    assert await person.outcome() == "sent"


async def test_a_refusal_that_cannot_be_followed_by_another_try_ends_it(
    page: Page, practice: PracticeForm
) -> None:
    form = await filled(page, practice, ASHA)
    person = Person(page, form, Record())
    person.can_reopen = False
    practice.answer = Answer(422, {"code": "captcha-failed"})
    await person.press()

    assert await person.outcome() == Stop(reason="captcha")


async def test_an_answer_that_never_comes_ends_it_as_unconfirmed(
    page: Page, practice: PracticeForm
) -> None:
    form = await filled(page, practice, ASHA)
    person = Person(page, form, Record())
    practice.answer = None
    await person.press()

    assert await person.outcome() == "unconfirmed"
