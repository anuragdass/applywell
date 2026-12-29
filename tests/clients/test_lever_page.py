import asyncio
from collections.abc import Sequence

import pytest
from playwright.async_api import Page, expect

from applywell.clients.application_page import FormNotThereError
from applywell.clients.lever_page import LeverPage
from applywell.clients.live_page import LivePage
from applywell.schemas.application_forms import Choice
from applywell.schemas.form_entries import (
    ChoiceEntry,
    EntryProblem,
    FileEntry,
    FormEntry,
    PhoneEntry,
    PlaceEntry,
    TextEntry,
    TextForFileEntry,
    TickEntry,
)
from applywell.schemas.submission_states import SendingOutcome, Stop
from applywell.services.places import place_spellings
from tests.practice_lever import (
    ACME,
    CARD,
    COMMENTS,
    CONSENT,
    JOB_ID,
    PRONOUNS,
    PracticeLever,
    asked,
    boxes,
    line,
    menu,
    paragraph,
    section,
)

_POSTS_ELSEWHERE = """() => {
  const form = document.createElement("form");
  form.method = "post";
  form.action = "https://elsewhere.practice.test/";
  document.body.append(form);
  form.submit();
}"""
RESUME = b"%PDF-1.7 an invented resume"
FILE = FileEntry(
    question_id="resume", name="asha.pdf", media_type="application/pdf", content=RESUME
)
STANDARD: Sequence[FormEntry] = (
    TextEntry(question_id="name", text="Asha Testwell"),
    TextEntry(question_id="email", text="asha@example.com"),
    FILE,
)


async def opened(page: Page, practice: PracticeLever) -> LeverPage:
    await practice.serve(page.context)
    form = LeverPage(page, step_seconds=1, load_seconds=2)
    await form.open(ACME, JOB_ID)
    return form


async def filled(
    page: Page, practice: PracticeLever, *entries: FormEntry
) -> tuple[LeverPage, tuple[EntryProblem, ...]]:
    form = await opened(page, practice)
    return form, await form.fill((*STANDARD, *entries))


def chosen(*labels: str) -> tuple[Choice, ...]:
    return tuple(Choice(id=f"id-{label}", label=label) for label in labels)


async def value(page: Page, name: str) -> str:
    return await page.locator(f"[name='{name}']").input_value()


class Record:
    """Stands for the database: whether the application may leave, and how often it asked."""

    def __init__(self, *, allows: bool = True) -> None:
        self.allows = allows
        self.asked = 0

    async def begin(self) -> bool:
        self.asked += 1
        return self.allows


async def test_the_standard_fields_and_the_resume_are_entered(page: Page) -> None:
    practice = PracticeLever(COMMENTS)

    _, problems = await filled(
        page,
        practice,
        PhoneEntry(question_id="phone", number="+919900000001"),
        TextEntry(question_id="comments", text="One line\nand another"),
    )

    assert problems == ()
    assert await value(page, "name") == "Asha Testwell"
    assert await value(page, "phone") == "+919900000001"
    assert await value(page, "comments") == "One line\nand another"
    [upload] = practice.uploads
    assert b'filename="asha.pdf"' in upload


async def test_nothing_that_the_page_takes_from_the_resume_is_sent(page: Page) -> None:
    practice = PracticeLever()
    practice.read_from_resume = {
        "name": "A. Testwell",
        "org": "Example Mill",
        "phone": "+1",
        "location": "Boston",
        "selectedLocation": "Boston",
    }

    _, problems = await filled(page, practice)

    assert problems == ()
    assert await value(page, "name") == "Asha Testwell"
    for name in ("org", "phone", "location", "selectedLocation"):
        assert await value(page, name) == ""


async def test_a_resume_that_the_page_cannot_read_is_attached_all_the_same(page: Page) -> None:
    practice = PracticeLever()
    practice.read_from_resume = None

    form, problems = await filled(page, practice)

    assert problems == ()
    assert await form.send(Record().begin) == "sent"


@pytest.mark.parametrize(
    ("control", "entry", "holds"),
    [
        (menu(f"{CARD}[field0]", ("Oak", "Elm")), chosen("Elm"), ["Elm"]),
        (boxes(f"{CARD}[field0]", ("Oak", "Elm")), chosen("Elm"), ["Elm"]),
        (
            boxes(f"{CARD}[field0]", ("Oak", "Elm", "Ash"), kind="checkbox", required=True),
            chosen("Oak", "Ash"),
            ["Oak", "Ash"],
        ),
    ],
)
async def test_choices_are_made_by_their_words(
    page: Page, control: str, entry: tuple[Choice, ...], holds: list[str]
) -> None:
    card = section("Trees", asked("Your tree?", control, required=True))

    _, problems = await filled(
        page, PracticeLever(card), ChoiceEntry(question_id=f"{CARD}[field0]", choices=entry)
    )

    assert problems == ()
    sent = await page.evaluate(
        "(name) => new FormData(document.querySelector('form')).getAll(name)", f"{CARD}[field0]"
    )
    assert sent == holds


async def test_own_words_beside_a_choice_and_a_consent(page: Page) -> None:
    pronouns = ChoiceEntry(question_id="pronouns", choices=chosen("Custom"), free_text="any")

    _, problems = await filled(
        page,
        PracticeLever(PRONOUNS, CONSENT),
        pronouns,
        TickEntry(question_id="consent[marketing]"),
    )

    assert problems == ()
    assert await page.locator("#customPronounsTextField").input_value() == "any"
    assert await page.locator("[name='consent[marketing]'][value='1']").is_checked()


@pytest.mark.parametrize(
    ("place", "found"),
    [
        ("Kolkata, West Bengal, India", "Kolkata, West Bengal, IND"),
        ("Hyderabad, India", "Hyderabad, Telangana, IND"),
        ("Bengaluru, Karnataka, India", "Bengaluru, Bengaluru Urban, Karnataka, IND"),
        ("austin, texas, united states", "Austin, TX, USA"),
        ("Austin, MN, USA", "Austin, MN, USA"),
        ("New York, United States", "New York, USA"),
    ],
)
async def test_a_place_is_taken_from_the_list_of_the_page(
    page: Page, place: str, found: str
) -> None:
    _, problems = await filled(
        page, PracticeLever(), PlaceEntry(question_id="location", parts=place_spellings(place))
    )

    assert problems == ()
    assert await value(page, "location") == found
    assert found in await value(page, "selectedLocation")


AUSTINS = ("Austin, TX, USA", "Austin, MN, USA")


@pytest.mark.parametrize(
    ("entry", "obstacle", "offered"),
    [
        (
            PlaceEntry(question_id="location", parts=place_spellings("Austin, United States")),
            "not_offered",
            AUSTINS,
        ),
        (
            PlaceEntry(question_id="location", parts=place_spellings("Pune, India")),
            "not_offered",
            (),
        ),
        (TextEntry(question_id="nickname", text="Ash"), "not_on_page", ()),
        (TextForFileEntry(question_id="cover_letter", text="Hello"), "not_on_page", ()),
        (TickEntry(question_id="consent[store]"), "not_on_page", ()),
        (
            ChoiceEntry(question_id=f"{CARD}[field0]", choices=chosen("Yew")),
            "not_offered",
            ("Select...", "Oak", "Elm"),
        ),
        (
            ChoiceEntry(question_id=f"{CARD}[field1]", choices=chosen("Yew")),
            "not_offered",
            ("Oak", "Elm"),
        ),
        (TextEntry(question_id=f"{CARD}[field2]", text="Ash tree"), "too_long", ()),
        (TextEntry(question_id=f"{CARD}[field3]", text="Hidden"), "not_on_page", ()),
    ],
)
async def test_what_the_page_does_not_take_is_named(
    page: Page, entry: FormEntry, obstacle: str, offered: tuple[str, ...]
) -> None:
    trees = section(
        "Trees",
        asked("One?", menu(f"{CARD}[field0]", ("Oak", "Elm"))),
        asked("Two?", boxes(f"{CARD}[field1]", ("Oak", "Elm"))),
        asked("Three?", line(f"{CARD}[field2]", more='maxlength="4"')),
    )
    hidden = section("Not yet", asked("Four?", line(f"{CARD}[field3]")), more="hidden")

    _, [problem] = await filled(page, PracticeLever(trees, hidden), entry)

    assert (problem.question_id, problem.obstacle) == (entry.question_id, obstacle)
    assert problem.offered == offered
    assert await value(page, "location") == ""


async def test_a_slow_search_for_places_is_waited_for(page: Page) -> None:
    practice = PracticeLever()
    practice.place_search_seconds = 1.3

    _, problems = await filled(
        page,
        practice,
        PlaceEntry(question_id="location", parts=place_spellings("Hyderabad, India")),
    )

    assert problems == ()


async def test_a_place_that_does_not_stay_is_told(page: Page) -> None:
    practice = PracticeLever()
    practice.sends["forgetsPlaces"] = True

    _, problems = await filled(
        page,
        practice,
        PlaceEntry(question_id="location", parts=place_spellings("Hyderabad, India")),
    )

    assert [(one.question_id, one.obstacle) for one in problems] == [("location", "not_taken")]


async def test_what_the_page_needs_besides_is_named_in_its_words(page: Page) -> None:
    trees = section(
        "Trees",
        asked("One?", menu(f"{CARD}[field0]", ("Oak",), required=True), required=True),
        asked("Two?", boxes(f"{CARD}[field1]", ("Oak",), required=True), required=True),
        asked(
            "Three?",
            boxes(f"{CARD}[field2]", ("Oak",), kind="checkbox", required=True),
            required=True,
        ),
        asked("Four?", paragraph(f"{CARD}[field3]", required=True), required=True),
        asked("Five?", paragraph(f"{CARD}[field4]")),
    )
    form = await opened(page, PracticeLever(trees))

    problems = await form.fill(())

    assert {one.obstacle for one in problems} == {"unanswered"}
    assert [one.asked for one in problems] == [
        "Resume/CV",
        "Full name",
        "Email",
        "One?",
        "Two?",
        "Three?",
        "Four?",
    ]


async def test_a_page_without_its_form_is_told(page: Page) -> None:
    practice = PracticeLever()
    practice.has_form = False

    with pytest.raises(FormNotThereError):
        await opened(page, practice)


async def test_an_application_is_recorded_and_then_sent(page: Page) -> None:
    practice = PracticeLever()
    form, _ = await filled(page, practice)

    async def begin() -> bool:
        assert practice.applications == []
        return True

    assert await form.send(begin) == "sent"
    [arrived] = practice.applications
    # A browser cannot always show the files of what it sends.
    assert not arrived or b"Asha Testwell" in arrived


async def test_nothing_leaves_when_it_may_not(page: Page) -> None:
    practice = PracticeLever()
    form, _ = await filled(page, practice)

    assert await form.send(Record(allows=False).begin) is None
    assert practice.applications == []


async def test_a_page_that_sends_twice_gets_through_once(page: Page) -> None:
    practice, record = PracticeLever(), Record()
    practice.sends["times"] = 3
    form, _ = await filled(page, practice)

    assert await form.send(record.begin) == "sent"
    assert (record.asked, len(practice.applications)) == (1, 1)


async def test_a_page_that_sends_by_itself_does_not_get_through(page: Page) -> None:
    practice = PracticeLever()
    form, _ = await filled(page, practice)

    async with page.expect_event("requestfailed"):
        await page.locator("[name=name]").press("Enter", no_wait_after=True)

    assert practice.applications == []
    assert await value(page, "name") == "Asha Testwell"
    assert await form.send(Record().begin) == "sent"


async def test_a_captcha_is_left_to_the_person(page: Page) -> None:
    practice, record = PracticeLever(), Record()
    practice.sends["captcha"] = "challenges"
    form, _ = await filled(page, practice)

    assert await form.send(record.begin) == Stop(reason="captcha")
    assert (record.asked, practice.applications) == (0, [])


async def test_a_page_that_does_nothing_is_reported_as_that(page: Page) -> None:
    practice = PracticeLever()
    practice.sends["captcha"] = "silent"
    form, _ = await filled(page, practice)

    assert await form.send(Record().begin) == Stop(reason="no_reaction")


async def test_what_the_page_refuses_is_named_and_nothing_is_sent(page: Page) -> None:
    practice, record = PracticeLever(), Record()
    form, _ = await filled(page, practice, TextEntry(question_id="email", text="asha"))

    assert await form.send(record.begin) == Stop(
        reason="page_differs",
        problems=(EntryProblem(question_id="email", obstacle="not_taken", asked="Email"),),
    )
    assert (record.asked, practice.applications) == (0, [])


@pytest.mark.parametrize(
    ("status", "leads_to", "outcome"),
    [
        (303, "/acme/another/thanks", "sent"),
        (302, "/acme/another/apply", "unconfirmed"),
        (200, None, "unconfirmed"),
        (500, None, "unconfirmed"),
        (400, None, Stop(reason="refused")),
    ],
)
async def test_only_what_leads_to_the_confirmation_was_certainly_sent(
    page: Page, status: int, leads_to: str | None, outcome: SendingOutcome | Stop
) -> None:
    practice = PracticeLever()
    practice.status, practice.leads_to = status, leads_to
    form, _ = await filled(page, practice)

    assert await form.send(Record().begin) == outcome


async def test_a_connection_that_breaks_leaves_it_unconfirmed(page: Page) -> None:
    practice = PracticeLever()
    practice.answers = False
    form, _ = await filled(page, practice)

    assert await form.send(Record().begin) == "unconfirmed"


async def test_the_person_can_send_it_themselves(page: Page) -> None:
    practice, record = PracticeLever(), Record()
    practice.sends["captcha"] = "challenges"
    form, _ = await filled(page, practice)

    async def never() -> bool:
        raise AssertionError

    following = asyncio.create_task(form.follow_the_person(record.begin, never, asyncio.Event()))
    await page.locator("#hcaptchaResponseInput").evaluate("(field) => { field.value = 'solved'; }")
    await page.locator("#btn-submit").click(no_wait_after=True)

    assert await following == "sent"
    assert (record.asked, len(practice.applications)) == (1, 1)


@pytest.mark.parametrize("allows", [True, False])
async def test_the_person_sends_it_from_the_live_view_once_and_goes_nowhere_else(
    page: Page, *, allows: bool
) -> None:
    practice, record = PracticeLever(), Record(allows=allows)
    form, _ = await filled(page, practice)
    live = LivePage(page, picture_quality=60, sends_an_application=form.sends_an_application)

    async def never() -> bool:
        raise AssertionError

    async with live.shown():
        await page.evaluate("location.href = 'https://elsewhere.practice.test/'")
        await page.evaluate(_POSTS_ELSEWHERE)
        following = asyncio.create_task(
            form.follow_the_person(record.begin, never, asyncio.Event())
        )
        await expect(page.locator("#application-form")).to_be_visible()
        await page.locator("#btn-submit").dblclick(no_wait_after=True)
        outcome = await following

    assert outcome == ("sent" if allows else None)
    assert (record.asked, len(practice.applications)) == (1, int(allows))
