import asyncio
from collections.abc import Sequence
from datetime import date

import pytest
from playwright.async_api import Page
from pydantic import JsonValue

from applywell.clients.application_page import FormNotThereError
from applywell.clients.ashby_page import AshbyPage
from applywell.schemas.application_forms import Choice
from applywell.schemas.form_entries import (
    ChoiceEntry,
    DateEntry,
    EntryProblem,
    FileEntry,
    FormEntry,
    PlaceEntry,
    TextEntry,
    TickEntry,
)
from applywell.schemas.submission_states import SendingOutcome, Stop
from applywell.services.places import place_spellings
from tests.practice_ashby import (
    ACCEPTED,
    ACME,
    JOB_ID,
    Json,
    PracticeAshby,
    answer,
    entry,
    failed,
    options,
    refused,
    section,
    submitted,
    wrong,
)

RESUME = b"%PDF-1.7 an invented resume"
STANDARD: Sequence[FormEntry] = (
    TextEntry(question_id="_systemfield_name", text="Asha Testwell"),
    TextEntry(question_id="_systemfield_email", text="asha@example.com"),
    FileEntry(
        question_id="_systemfield_resume",
        name="asha.pdf",
        media_type="application/pdf",
        content=RESUME,
    ),
)
TREES = ("Oak", "Elm", "Ash", "Yew", "Fir", "Pine", "Lime", "Beech", "Alder")


async def opened(page: Page, practice: PracticeAshby) -> AshbyPage:
    await practice.serve(page.context)
    form = AshbyPage(page, step_seconds=1, load_seconds=2)
    await form.open(ACME, JOB_ID)
    return form


async def filled(
    page: Page, practice: PracticeAshby, *entries: FormEntry
) -> tuple[AshbyPage, tuple[EntryProblem, ...]]:
    form = await opened(page, practice)
    return form, await form.fill((*STANDARD, *entries))


def chosen(question_id: str, *labels: str) -> ChoiceEntry:
    choices = tuple(Choice(id=f"id-{label}", label=label) for label in labels)
    return ChoiceEntry(question_id=question_id, choices=choices)


def place(text: str) -> PlaceEntry:
    return PlaceEntry(question_id="_systemfield_location", parts=place_spellings(text))


def asking(*entries: Json, surveys: Sequence[Json] = (), more: Json | None = None) -> PracticeAshby:
    return PracticeAshby(answer(section(*entries), surveys=surveys, more=more))


class Record:
    """Stands for the database: whether the application may leave, and how often it asked."""

    def __init__(self, *, allows: bool = True) -> None:
        self.allows = allows
        self.asked = 0

    async def begin(self) -> bool:
        self.asked += 1
        return self.allows


async def test_the_standard_fields_and_the_resume_are_entered_and_kept(page: Page) -> None:
    practice = PracticeAshby()

    _, problems = await filled(page, practice, TextEntry(question_id="7a10", text="+919900000001"))

    assert problems == ()
    assert practice.saved == {
        "_systemfield_name": "Asha Testwell",
        "_systemfield_email": "asha@example.com",
        "_systemfield_resume": "a-handle",
        "7a10": "+919900000001",
    }
    assert len(practice.uploads) == 1
    assert "ApiAutofillApplicationFormWithUploadedResume" not in practice.operations


@pytest.mark.parametrize(
    ("asked", "given", "kept"),
    [
        (entry("q", "Why?", "LongText"), TextEntry(question_id="q", text="One\nTwo"), "One\nTwo"),
        (entry("q", "Years?", "Number"), TextEntry(question_id="q", text="4"), "4"),
        (
            entry("q", "Site?", "Url"),
            TextEntry(question_id="q", text="asha.example.com"),
            "asha.example.com",
        ),
        (
            entry("q", "Start?", "Date"),
            DateEntry(question_id="q", day=date(2027, 2, 1)),
            "2027-02-01",
        ),
        (entry("q", "Moving?", "Boolean"), chosen("q", "Yes"), True),
        (entry("q", "Moving?", "Boolean"), chosen("q", "No"), False),
        (
            entry("q", "Tree?", "ValueSelect", more=options("Oak", "Elm")),
            chosen("q", "Elm"),
            "Elm",
        ),
        (
            entry("q", "Tree?", "ValueSelect", more=options(*TREES)),
            chosen("q", "Ash"),
            "Ash",
        ),
        (
            entry("q", "Trees?", "MultiValueSelect", more=options("Oak", "Elm", "Ash")),
            chosen("q", "Oak", "Ash"),
            ["Oak", "Ash"],
        ),
    ],
)
async def test_every_kind_of_question_is_answered(
    page: Page, asked: Json, given: FormEntry, kept: JsonValue
) -> None:
    practice = asking(asked | {"isRequired": True}, entry("after", "And then?", "Boolean"))

    _, problems = await filled(page, practice, given, chosen("after", "Yes"))

    assert problems == ()
    assert practice.saved["q"] == kept
    assert practice.saved["after"] is True


@pytest.mark.parametrize(
    ("written", "found"),
    [
        ("Kolkata, West Bengal, India", "Kolkata, West Bengal, India"),
        ("Hyderabad, India", "Hyderabad, Telangana, India"),
        ("Austin, TX, USA", "Austin, Texas, United States"),
        ("India", "India"),
    ],
)
async def test_a_place_is_taken_from_the_list_of_the_page(
    page: Page, written: str, found: str
) -> None:
    practice = PracticeAshby()

    _, problems = await filled(page, practice, place(written))

    assert problems == ()
    assert practice.saved["_systemfield_location"] == {"text": found}


async def test_consents_to_messages_are_given_one_by_one(page: Page) -> None:
    practice = asking(
        more={"shouldAskForTextingConsent": True, "shouldAskForWhatsAppConsent": True}
    )

    _, problems = await filled(
        page, practice, chosen("smsConsent", "Yes"), chosen("whatsAppConsent", "No")
    )

    assert problems == ()
    assert practice.saved["smsConsent"] == "given"
    assert practice.saved["whatsAppConsent"] == "notGiven"


async def test_a_consent_that_is_asked_alone_has_no_name(page: Page) -> None:
    practice = asking(more={"shouldAskForTextingConsent": True})

    _, [problem] = await filled(
        page, practice, chosen("smsConsent", "No"), chosen("whatsAppConsent", "Yes")
    )

    assert practice.saved["smsConsent"] == "notGiven"
    assert (problem.question_id, problem.obstacle) == ("whatsAppConsent", "not_on_page")


@pytest.mark.parametrize(
    ("given", "obstacle", "offered"),
    [
        (
            place("Austin, United States"),
            "not_offered",
            ("Austin, Texas, United States", "Austin, Minnesota, United States"),
        ),
        (place("Pune, India"), "not_offered", ()),
        (chosen("few", "Yew"), "not_offered", ("Oak", "Elm")),
        (chosen("many", "Maple"), "not_offered", TREES),
        (TextEntry(question_id="site", text="nowhere"), "not_taken", ()),
        (TextEntry(question_id="unknown", text="Hello"), "not_on_page", ()),
        (TickEntry(question_id="few"), "not_on_page", ()),
    ],
)
async def test_what_the_page_does_not_take_is_named(
    page: Page, given: FormEntry, obstacle: str, offered: tuple[str, ...]
) -> None:
    practice = asking(
        entry("few", "Tree?", "ValueSelect", more=options("Oak", "Elm")),
        entry("many", "Tree?", "ValueSelect", more=options(*TREES)),
        entry("site", "Site?", "Url"),
        entry("after", "And then?", "Boolean"),
    )

    _, [problem] = await filled(page, practice, given, chosen("after", "Yes"))

    assert (problem.question_id, problem.obstacle) == (given.question_id, obstacle)
    assert problem.offered == offered
    assert given.question_id not in practice.saved
    assert practice.saved["after"] is True


async def test_an_answer_that_ashby_could_not_save_is_told(page: Page) -> None:
    practice = PracticeAshby()
    practice.cannot_save = {"_systemfield_name", "_systemfield_resume"}

    _, problems = await filled(page, practice)

    assert await page.locator("#_systemfield_name").input_value() == "Asha Testwell"
    assert [(one.question_id, one.obstacle) for one in problems] == [
        ("_systemfield_name", "not_taken"),
        ("_systemfield_resume", "not_taken"),
    ]


async def test_an_answer_whose_saving_never_ends_is_told(page: Page) -> None:
    practice = PracticeAshby()
    practice.save_seconds = 2.5
    form = await opened(page, practice)

    [problem, *_] = await form.fill(STANDARD[:1])

    assert (problem.question_id, problem.obstacle) == ("_systemfield_name", "not_taken")


async def test_a_choice_that_does_not_stay_is_told(page: Page) -> None:
    practice = PracticeAshby()
    practice.behaves["forgetsChoices"] = True

    _, [problem] = await filled(page, practice, place("Hyderabad, India"))

    assert (problem.question_id, problem.obstacle) == ("_systemfield_location", "not_taken")


async def test_what_the_page_needs_besides_is_named_in_its_words(page: Page) -> None:
    practice = asking(
        entry("one", "One?", "ValueSelect", required=True, more=options("Oak", "Elm")),
        entry("two", "Two?", "ValueSelect", required=True, more=options(*TREES)),
        entry("three", "Three?", "Boolean", required=True),
        entry("four", "Four?", "Date", required=True),
        entry("five", "Five?", "LongText"),
        entry("six", "Six?", "LongText", required=True) | {"isHidden": True},
    )
    form = await opened(page, practice)

    problems = await form.fill(())

    assert {one.obstacle for one in problems} == {"unanswered"}
    assert [one.asked for one in problems] == [
        "Full Name",
        "Email",
        "Resume",
        "One?",
        "Two?",
        "Three?",
        "Four?",
    ]


async def test_a_job_that_is_gone_has_no_form(page: Page) -> None:
    with pytest.raises(FormNotThereError):
        await opened(page, PracticeAshby({"data": {"jobPosting": None}}))


async def test_an_application_is_recorded_and_then_sent(page: Page) -> None:
    practice = PracticeAshby()
    form, _ = await filled(page, practice)

    async def begin() -> bool:
        assert practice.applications == []
        return True

    assert await form.send(begin) == "sent"
    assert practice.applications == ["ApiSubmitSingleApplicationFormAction"]


async def test_an_application_with_a_survey_is_sent_as_one(page: Page) -> None:
    gender = entry("_systemfield_eeoc_gender", "Gender", "ValueSelect", more=options("A", "B"))
    practice = asking(surveys=[section(gender)])
    practice.says = submitted(ACCEPTED, surveys=[ACCEPTED])
    form, problems = await filled(page, practice, chosen("_systemfield_eeoc_gender", "B"))

    assert problems == ()
    assert practice.saved["_systemfield_eeoc_gender"] == "B"
    assert await form.send(Record().begin) == "sent"
    assert practice.applications == ["ApiSubmitMultipleFormsAction"]


async def test_nothing_leaves_when_it_may_not(page: Page) -> None:
    practice = PracticeAshby()
    form, _ = await filled(page, practice)

    assert await form.send(Record(allows=False).begin) is None
    assert practice.applications == []


async def test_a_page_that_sends_twice_gets_through_once(page: Page) -> None:
    practice, record = PracticeAshby(), Record()
    practice.behaves["times"] = 3
    form, _ = await filled(page, practice)

    assert await form.send(record.begin) == "sent"
    assert (record.asked, len(practice.applications)) == (1, 1)


async def test_a_page_that_is_still_saving_is_waited_for(page: Page) -> None:
    practice = PracticeAshby()
    form, _ = await filled(page, practice)
    practice.save_seconds = 0.6
    async with page.expect_request("**/*op=ApiSetFormValue"):
        await page.locator("#_systemfield_name").fill("Asha T.")

    assert await form.send(Record().begin) == "sent"
    assert practice.saved["_systemfield_name"] == "Asha T."


@pytest.mark.parametrize("means", ["class", "style"])
async def test_a_notice_that_is_only_hidden_counts_as_gone(page: Page, means: str) -> None:
    practice = PracticeAshby()
    practice.behaves["hidesNotices"] = means
    form, _ = await filled(page, practice)
    practice.save_seconds = 0.3

    assert await form.send(Record().begin) == "sent"
    assert practice.applications == ["ApiSubmitSingleApplicationFormAction"]


async def test_a_script_that_holds_the_words_of_the_notice_is_no_notice(page: Page) -> None:
    practice = PracticeAshby()
    practice.behaves["captcha"] = "silent"
    form, _ = await filled(page, practice)
    await page.evaluate(
        """() => {
          window.presses = 0;
          document.querySelector(".ashby-application-form-submit-button").onclick = () => {
            window.presses += 1;
            const script = document.createElement("script");
            script.textContent = `"please try again when they're finished"`;
            document.body.append(script);
          };
        }"""
    )

    assert await form.send(Record().begin) == Stop(reason="no_reaction")
    assert await page.evaluate("window.presses") == 1


async def test_a_button_that_is_locked_at_the_second_press_is_left_to_the_person(
    page: Page,
) -> None:
    practice = PracticeAshby()
    practice.behaves["locksWhileSaving"] = True
    form, _ = await filled(page, practice)
    practice.save_seconds = 0.3

    assert await form.send(Record().begin) == Stop(reason="captcha")
    assert practice.applications == []


async def test_a_failed_check_for_robots_is_left_to_the_person(page: Page) -> None:
    practice, record = PracticeAshby(), Record()
    practice.behaves["captcha"] = "fails"
    form, _ = await filled(page, practice)

    assert await form.send(record.begin) == Stop(reason="captcha")
    assert (record.asked, practice.applications) == (0, [])


@pytest.mark.parametrize("captcha", ["waits", "challenges"])
async def test_a_check_that_does_not_end_is_left_to_the_person(page: Page, captcha: str) -> None:
    practice, record = PracticeAshby(), Record()
    practice.behaves["captcha"] = captcha
    form, _ = await filled(page, practice)

    assert await form.send(record.begin) == Stop(reason="captcha")
    assert (record.asked, practice.applications) == (0, [])


async def test_a_challenge_is_noticed_as_soon_as_it_is_shown(page: Page) -> None:
    practice = PracticeAshby()
    practice.behaves["captcha"] = "challenges"
    form = AshbyPage(page, step_seconds=5, load_seconds=60)
    await practice.serve(page.context)
    await form.open(ACME, JOB_ID)

    async with asyncio.timeout(20):
        assert await form.send(Record().begin) == Stop(reason="captcha")


async def test_a_page_that_does_nothing_is_reported_as_that(page: Page) -> None:
    practice = PracticeAshby()
    practice.behaves["captcha"] = "silent"
    form, _ = await filled(page, practice)

    assert await form.send(Record().begin) == Stop(reason="no_reaction")


@pytest.mark.parametrize(
    ("says", "outcome"),
    [
        (submitted(ACCEPTED, surveys=[ACCEPTED, ACCEPTED]), "sent"),
        (submitted(ACCEPTED, surveys=[ACCEPTED, refused()]), "unconfirmed"),
        (submitted(refused(), surveys=[ACCEPTED]), Stop(reason="answers_refused")),
        (submitted(ACCEPTED, blocked="<p>You applied before.</p>"), Stop(reason="refused")),
        (
            submitted(refused(wrong("_systemfield_email"), {"message": "Something else"})),
            Stop(
                reason="answers_refused",
                problems=(
                    EntryProblem(
                        question_id="_systemfield_email", obstacle="not_taken", asked="Email"
                    ),
                ),
            ),
        ),
        (failed("RECAPTCHA_SCORE_BELOW_THRESHOLD"), Stop(reason="captcha")),
        (failed("JOB_POSTING_IS_CLOSED"), Stop(reason="refused")),
        (failed(), "unconfirmed"),
        ({"data": None}, "unconfirmed"),
    ],
)
async def test_the_answer_of_ashby_decides_what_became_of_it(
    page: Page, says: Json, outcome: SendingOutcome | Stop
) -> None:
    practice = PracticeAshby()
    practice.says = says
    form, _ = await filled(page, practice)

    assert await form.send(Record().begin) == outcome


@pytest.mark.parametrize(
    ("status", "outcome"), [(400, Stop(reason="refused")), (500, "unconfirmed")]
)
async def test_an_answer_that_says_nothing_is_judged_by_its_status(
    page: Page, status: int, outcome: SendingOutcome | Stop
) -> None:
    practice = PracticeAshby()
    practice.says, practice.status = None, status
    form, _ = await filled(page, practice)

    assert await form.send(Record().begin) == outcome


async def test_a_connection_that_breaks_leaves_it_unconfirmed(page: Page) -> None:
    practice = PracticeAshby()
    practice.answers = False
    form, _ = await filled(page, practice)

    assert await form.send(Record().begin) == "unconfirmed"


async def press_once_all_is_saved(page: Page) -> None:
    await page.evaluate("document.activeElement.blur()")
    await page.wait_for_function("saving.size === 0")
    await page.locator(".ashby-application-form-submit-button").click(no_wait_after=True)


async def test_the_person_can_correct_an_answer_and_send_it_themselves(page: Page) -> None:
    practice, record = PracticeAshby(), Record()
    practice.says = submitted(refused(wrong("_systemfield_email")))
    form, _ = await filled(page, practice)
    refusals = asyncio.Event()

    async def reopen() -> bool:
        practice.says = submitted(ACCEPTED)
        refusals.set()
        return True

    following = asyncio.create_task(form.follow_the_person(record.begin, reopen, asyncio.Event()))
    async with asyncio.timeout(20):
        await press_once_all_is_saved(page)
        await refusals.wait()
        await page.locator("#_systemfield_email").fill("asha.t@example.com")
        await press_once_all_is_saved(page)

        assert await following == "sent"
    assert practice.saved["_systemfield_email"] == "asha.t@example.com"
    assert (record.asked, len(practice.applications)) == (2, 2)
