from collections.abc import AsyncGenerator, Mapping, Sequence

import pytest
from playwright.async_api import BrowserContext, Page, async_playwright
from pydantic import JsonValue

from applywell.clients.greenhouse_page import FormNotThereError, GreenhousePage
from applywell.schemas.application_forms import Choice
from applywell.schemas.form_entries import (
    ChoiceEntry,
    EntryProblem,
    FileEntry,
    FormEntry,
    JobRow,
    JobsEntry,
    PhoneEntry,
    PlaceEntry,
    StudiesEntry,
    StudyRow,
    TextEntry,
    TextForFileEntry,
    TickEntry,
)
from applywell.schemas.resume_facts import PartialDate
from tests.practice_form import PracticeForm

RESUME = b"%PDF-1.7 an invented resume"
type Part = Mapping[str, JsonValue]


@pytest.fixture(scope="module")
async def context() -> AsyncGenerator[BrowserContext]:
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        yield await chromium.new_context()
        await chromium.close()


@pytest.fixture
async def page(context: BrowserContext) -> AsyncGenerator[Page]:
    opened = await context.new_page()
    yield opened
    await opened.close()
    await context.unroute_all()


async def filled(
    page: Page, parts: Sequence[Part], *entries: FormEntry, practice: PracticeForm | None = None
) -> tuple[EntryProblem, ...]:
    await (practice or PracticeForm(parts)).serve(page.context)
    form = GreenhousePage(page, step_seconds=2, load_seconds=5)
    await form.open("acme", "42")
    return await form.fill(entries)


def chosen(*labels: str) -> tuple[Choice, ...]:
    return tuple(Choice(id=f"id-{label}", label=label) for label in labels)


def text(field_id: str = "first_name", **more: JsonValue) -> Part:
    return {"kind": "textField", "id": field_id, "label": "First name", "required": True, **more}


def menu(field_id: str = "question_1", **more: JsonValue) -> Part:
    options: list[JsonValue] = ["Yes", "No", "Rather not say"]
    return {"kind": "menu", "id": field_id, "label": "Pick", "options": options, **more}


async def shown(page: Page, field_id: str) -> list[str]:
    control = page.locator(".select__control").filter(has=page.locator(f"[id='{field_id}']"))
    return await control.locator(
        ".select__single-value, .select__multi-value__label"
    ).all_inner_texts()


async def value(page: Page, field_id: str) -> str:
    return await page.locator(f"[id='{field_id}']").input_value()


async def test_text_is_written_once_the_page_takes_it(page: Page) -> None:
    problems = await filled(
        page,
        [text(), text("question_2", long=True)],
        TextEntry(question_id="first_name", text="Asha"),
        TextEntry(question_id="question_2", text="One line\nand another"),
    )

    assert problems == ()
    assert await value(page, "first_name") == "Asha"
    assert await value(page, "question_2") == "One line\nand another"


@pytest.mark.parametrize(
    ("part", "entry", "obstacle"),
    [
        (text(maxlength=4), TextEntry(question_id="first_name", text="Ashaa"), "too_long"),
        (text(maxlength=1), TextEntry(question_id="first_name", text="\U0001f600"), "too_long"),
        (text(lossy=True), TextEntry(question_id="first_name", text="Ashaa"), "not_taken"),
        (text(required=False), TextEntry(question_id="nickname", text="Asha"), "not_on_page"),
        (text(required=False), TickEntry(question_id="nickname"), "not_on_page"),
        (
            text(required=False),
            ChoiceEntry(question_id="nickname", choices=chosen("A")),
            "not_on_page",
        ),
        (
            text(required=False),
            TextForFileEntry(question_id="cover_letter", text="Dear team"),
            "not_on_page",
        ),
        (text(required=False), PhoneEntry(question_id="phone", number="+91987"), "not_on_page"),
        (text(required=False), PlaceEntry(question_id="location", place="Kolkata"), "not_on_page"),
        (
            text(required=False),
            JobsEntry(
                question_id="employments",
                rows=(JobRow(employer="Acme", title=None, start=None, end=None, current=False),),
            ),
            "not_on_page",
        ),
        (
            text(required=False),
            StudiesEntry(
                question_id="educations",
                rows=(StudyRow(schools=(), degrees=(), disciplines=(), start=None, end=None),),
            ),
            "not_on_page",
        ),
    ],
)
async def test_what_the_page_does_not_take_is_reported(
    page: Page, part: Part, entry: FormEntry, obstacle: str
) -> None:
    [problem] = await filled(page, [part], entry)

    assert (problem.question_id, problem.obstacle) == (entry.question_id, obstacle)


async def test_the_country_of_a_phone_number_follows_the_number(page: Page) -> None:
    phone: Part = {"kind": "phone", "id": "phone", "label": "Phone", "required": True}

    assert (
        await filled(page, [phone], PhoneEntry(question_id="phone", number="+919876543210")) == ()
    )
    assert await shown(page, "country") == ["+91"]
    assert await value(page, "phone") == "+91 98765 43210"


async def test_a_number_of_a_country_the_page_does_not_know_is_reported(page: Page) -> None:
    phone: Part = {"kind": "phone", "id": "phone", "label": "Phone", "required": True}

    [problem] = await filled(page, [phone], PhoneEntry(question_id="phone", number="+99912345"))

    assert (problem.question_id, problem.obstacle) == ("phone", "not_taken")


async def test_choices_are_made_by_their_words(page: Page) -> None:
    problems = await filled(
        page,
        [menu("question_1"), menu("question_2", many=True)],
        ChoiceEntry(question_id="question_1", choices=chosen("No")),
        ChoiceEntry(question_id="question_2", choices=chosen("Rather  not say", "Yes")),
    )

    assert problems == ()
    assert await shown(page, "question_1") == ["No"]
    assert set(await shown(page, "question_2")) == {"Yes", "Rather not say"}


async def test_a_choice_the_page_no_longer_offers_is_reported_with_those_it_does(
    page: Page,
) -> None:
    problems = await filled(
        page,
        [menu("question_1", required=True), menu("question_2")],
        ChoiceEntry(question_id="question_1", choices=chosen("Maybe")),
        ChoiceEntry(question_id="question_2", choices=chosen("Yes")),
    )

    assert problems == (
        EntryProblem(
            question_id="question_1",
            obstacle="not_offered",
            offered=("Yes", "No", "Rather not say"),
        ),
    )
    assert await shown(page, "question_2") == ["Yes"]


async def test_a_question_that_only_an_answer_brings_up_is_answered_too(page: Page) -> None:
    race = menu("race", options=["Asian", "White"], label="Race")
    asks: Part = {
        "kind": "depending",
        "first": dict(menu("hispanic_ethnicity")),
        "answer": "No",
        "then": dict(race),
    }

    problems = await filled(
        page,
        [asks],
        ChoiceEntry(question_id="hispanic_ethnicity", choices=chosen("No")),
        ChoiceEntry(question_id="race", choices=chosen("Asian")),
    )

    assert problems == ()
    assert await shown(page, "race") == ["Asian"]


async def test_words_beside_a_choice_are_written_into_the_field_it_brings_up(page: Page) -> None:
    asks: Part = {
        "kind": "depending",
        "first": dict(menu("77", options=["A", "Other"])),
        "answer": "Other",
        "then": {"kind": "textField", "id": "77-freeform", "label": "Please specify"},
    }

    problems = await filled(
        page,
        [asks],
        ChoiceEntry(question_id="77", choices=chosen("Other"), free_text="My own words"),
    )

    assert problems == ()
    assert await value(page, "77-freeform") == "My own words"


async def test_boxes_are_ticked_by_their_ids(page: Page) -> None:
    countries: Part = {
        "kind": "boxes",
        "id": "question_3[]",
        "label": "Where",
        "required": True,
        "options": [{"id": "1", "label": "India"}, {"id": "2", "label": "India"}],
    }
    consent: Part = {"kind": "box", "id": "gdpr_consent_given", "label": "Agree", "required": True}

    problems = await filled(
        page,
        [countries, consent],
        ChoiceEntry(question_id="question_3[]", choices=(Choice(id="2", label="India"),)),
        TickEntry(question_id="gdpr_consent_given"),
    )

    assert problems == ()
    ticked = page.locator("input:checked")
    assert [await one.get_attribute("id") for one in await ticked.all()] == [
        "question_3[]_2",
        "gdpr_consent_given_1",
    ]


@pytest.mark.parametrize(
    ("place", "expected"),
    [
        ("Boston, United States", "Boston, Massachusetts, United States"),
        ("boston, england", "Boston, England, United Kingdom"),
        ("Hyderabad, Telangana, India", "Hyderabad, Telangana, India"),
        ("Kolkata, India", "Kolkata, West Bengal, India"),
    ],
)
async def test_the_one_place_that_fits_is_chosen(page: Page, place: str, expected: str) -> None:
    asked: Part = {"kind": "place", "required": True}

    assert await filled(page, [asked], PlaceEntry(question_id="location", place=place)) == ()
    assert await shown(page, "candidate-location") == [expected]


@pytest.mark.parametrize(
    ("place", "offered"),
    [
        (
            "Hyderabad, India",
            ("Hyderabad, Andhra Pradesh, India", "Hyderabad, Telangana, India"),
        ),
        (
            "Boston, India",
            ("Boston, England, United Kingdom", "Boston, Massachusetts, United States"),
        ),
        ("Nowhere, India", ()),
    ],
)
async def test_a_place_that_is_not_certain_is_left_to_the_person(
    page: Page, place: str, offered: tuple[str, ...]
) -> None:
    asked: Part = {"kind": "place", "required": True}

    problems = await filled(page, [asked], PlaceEntry(question_id="location", place=place))

    assert problems == (
        EntryProblem(question_id="location", obstacle="not_offered", offered=offered),
    )
    assert await shown(page, "candidate-location") == []


async def test_a_resume_is_attached_and_a_letter_written(page: Page) -> None:
    parts: list[Part] = [
        {"kind": "upload", "id": "resume", "label": "Resume/CV", "required": True},
        {"kind": "upload", "id": "cover_letter", "label": "Cover letter", "required": True},
    ]
    practice = PracticeForm(parts)

    problems = await filled(
        page,
        parts,
        FileEntry(
            question_id="resume",
            name="resume.pdf",
            media_type="application/pdf",
            content=RESUME,
        ),
        TextForFileEntry(question_id="cover_letter", text="Dear team"),
        practice=practice,
    )

    assert problems == ()
    assert practice.uploads == [RESUME]
    assert await value(page, "cover_letter_text") == "Dear team"


async def test_an_upload_that_fails_is_reported(page: Page) -> None:
    parts: list[Part] = [{"kind": "upload", "id": "resume", "label": "Resume", "required": True}]
    practice = PracticeForm(parts)
    practice.takes_uploads = False
    entry = FileEntry(
        question_id="resume", name="resume.pdf", media_type="application/pdf", content=RESUME
    )

    [problem] = await filled(page, parts, entry, practice=practice)

    assert (problem.question_id, problem.obstacle) == ("resume", "not_taken")


def job(employer: str, *, current: bool, end: PartialDate | None = None) -> JobRow:
    start = PartialDate(year=2019, month=6)
    return JobRow(employer=employer, title="Engineer", start=start, end=end, current=current)


async def test_every_job_gets_its_own_row(page: Page) -> None:
    earlier = job("Earlier", current=False, end=PartialDate(year=2021, month=12))

    problems = await filled(
        page,
        [{"kind": "jobs", "required": True}],
        JobsEntry(question_id="employments", rows=(job("Now", current=True), earlier)),
    )

    assert problems == ()
    assert await value(page, "company-name-0") == "Now"
    assert await page.locator("[id='end-date-year-0']").is_disabled()
    assert await value(page, "company-name-1") == "Earlier"
    assert await shown(page, "start-date-month-1") == ["June"]
    assert await shown(page, "end-date-month-1") == ["December"]
    assert await value(page, "end-date-year-1") == "2021"


async def test_what_the_jobs_do_not_say_is_asked_for(page: Page) -> None:
    without_month = job("Earlier", current=False, end=PartialDate(year=2021, month=None))

    problems = await filled(
        page,
        [{"kind": "jobs", "required": True}],
        JobsEntry(question_id="employments", rows=(without_month,)),
    )

    assert problems == (
        EntryProblem(question_id="employments", obstacle="unanswered", asked="End date month"),
    )


ALL_OF_A_STUDY: list[JsonValue] = [
    "school",
    "degree",
    "discipline",
    "start",
    "startYear",
    "end",
    "endYear",
]


async def test_studies_take_the_best_name_that_the_lists_have(page: Page) -> None:
    first = StudyRow(
        schools=("Boston University", "Other"),
        degrees=("Bachelor of Arts", "bachelor's degree"),
        disciplines=("Computer Science", "Other"),
        start=PartialDate(year=2015, month=8),
        end=PartialDate(year=2019, month=5),
    )
    second = StudyRow(
        schools=("Nowhere College", "Other"),
        degrees=("Master's Degree",),
        disciplines=("Weaving", "Other"),
        start=PartialDate(year=2019, month=8),
        end=PartialDate(year=2021, month=5),
    )

    problems = await filled(
        page,
        [{"kind": "studies", "required": True, "asks": ALL_OF_A_STUDY}],
        StudiesEntry(question_id="educations", rows=(first, second)),
    )

    assert problems == ()
    assert await shown(page, "school--0") == ["Boston University"]
    assert await shown(page, "degree--0") == ["Bachelor's Degree"]
    assert await shown(page, "discipline--0") == ["Computer Science"]
    assert await shown(page, "start-month--0") == ["August"]
    assert await value(page, "end-year--0") == "2019"
    assert await shown(page, "school--1") == ["Other"]
    assert await shown(page, "discipline--1") == ["Other"]


async def test_only_what_the_page_asks_of_a_study_is_entered(page: Page) -> None:
    study = StudyRow(
        schools=("Boston College",),
        degrees=("Certificate",),
        disciplines=("Computer Science",),
        start=PartialDate(year=2015, month=8),
        end=None,
    )

    problems = await filled(
        page,
        [{"kind": "studies", "required": True, "asks": ["school", "degree"]}],
        StudiesEntry(question_id="educations", rows=(study,)),
    )

    assert problems == (
        EntryProblem(question_id="educations", obstacle="unanswered", asked="Degree"),
    )
    assert await shown(page, "school--0") == ["Boston College"]


async def test_a_required_question_without_an_answer_is_reported_in_the_words_of_the_page(
    page: Page,
) -> None:
    parts: list[Part] = [
        text(label="Your  name"),
        menu("question_9", required=True, label="Do you agree?"),
        {"kind": "place", "required": True},
        {"kind": "phone", "id": "phone", "label": "Phone", "required": True},
        {"kind": "upload", "id": "resume", "label": "Resume/CV", "required": True},
        {"kind": "box", "id": "consent", "label": "I consent", "required": True},
        text("question_10", required=False),
    ]

    problems = await filled(page, parts)

    assert {(one.question_id, one.asked) for one in problems} == {
        ("first_name", "Your name"),
        ("question_9", "Do you agree?"),
        ("location", "Location (City)"),
        ("phone", "Country"),
        ("phone", "Phone"),
        ("resume", "Resume/CV"),
        ("consent", "I consent"),
    }
    assert {one.obstacle for one in problems} == {"unanswered"}


async def test_a_page_without_a_form_is_no_application(page: Page) -> None:
    async def without_form(context: BrowserContext) -> None:
        await context.route(
            "**/*", lambda route: route.fulfill(content_type="text/html", body="<p>Closed</p>")
        )

    await without_form(page.context)

    with pytest.raises(FormNotThereError):
        await GreenhousePage(page, step_seconds=2, load_seconds=5).open("acme", "42")
