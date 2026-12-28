import httpx2
import pytest

from applywell.clients.job_feed import (
    BoardNameInvalidError,
    BoardUnavailableError,
    FeedResponseInvalidError,
    JobIdInvalidError,
    JobNotFoundError,
)
from applywell.clients.lever import LeverClient
from applywell.config import Settings
from applywell.schemas.application_forms import ApplicationForm, FormNotice, Question
from applywell.schemas.job_boards import JobBoardAddress
from tests.practice_lever import (
    ACME,
    ADDRESS,
    CARD,
    COMMENTS,
    CONSENT,
    JOB_ID,
    PRONOUNS,
    SURVEY,
    application_page,
    asked,
    boxes,
    line,
    menu,
    paragraph,
    section,
)


async def read(
    settings: Settings,
    answer: str | httpx2.Response,
    board: JobBoardAddress = ACME,
    job_id: str = JOB_ID,
) -> tuple[ApplicationForm, list[str]]:
    requested: list[str] = []
    response = answer if isinstance(answer, httpx2.Response) else httpx2.Response(200, text=answer)

    def handler(request: httpx2.Request) -> httpx2.Response:
        requested.append(f"{request.method} {request.url}")
        return response

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        return await LeverClient(http, settings).read_application_form(board, job_id), requested


async def questions(settings: Settings, *sections: str) -> dict[str, Question]:
    form, _ = await read(settings, application_page(*sections))
    assert form.unreadable == ()
    return {question.id: question for question in form.questions}


async def test_the_fields_that_every_page_has(settings: Settings) -> None:
    form, requested = await read(settings, application_page())

    assert requested == [f"GET {ADDRESS}"]
    assert (form.platform, form.board, form.job_id) == ("lever", "acme", JOB_ID)
    assert [(one.id, one.kind, one.label, one.required) for one in form.questions] == [
        ("resume", "file", "Resume/CV", True),
        ("name", "short_text", "Full name", True),
        ("email", "short_text", "Email", True),
        ("phone", "short_text", "Phone", False),
        ("location", "location", "Current location", False),
        ("org", "short_text", "Current company", False),
    ]
    assert (form.unreadable, form.notices) == ((), ())


async def test_a_board_in_europe_has_its_own_address(settings: Settings) -> None:
    board = JobBoardAddress(platform="lever", name="acme", region="eu")

    _, requested = await read(settings, application_page(), board)

    assert requested == [f"GET https://jobs.eu.lever.co/acme/{JOB_ID}/apply"]


@pytest.mark.parametrize(
    ("controls", "kind", "choices"),
    [
        (line(f"{CARD}[field0]", required=True), "short_text", []),
        (paragraph(f"{CARD}[field0]", required=True), "long_text", []),
        (menu(f"{CARD}[field0]", ("Yes", "No"), required=True), "yes_no", ["Yes", "No"]),
        (menu(f"{CARD}[field0]", ("Oak", "Elm")), "single_choice", ["Oak", "Elm"]),
        (boxes(f"{CARD}[field0]", ("Oak", "Elm")), "single_choice", ["Oak", "Elm"]),
        (
            boxes(f"{CARD}[field0]", ("Oak & elm", "None"), kind="checkbox"),
            "multiple_choice",
            ["Oak & elm", "None"],
        ),
    ],
)
async def test_the_questions_of_the_employer(
    settings: Settings, controls: str, kind: str, choices: list[str]
) -> None:
    card = section("About trees", asked("Your tree?", controls, required=True, hint="Pick well"))

    found = (await questions(settings, card))[f"{CARD}[field0]"]

    assert (found.kind, found.label, found.description) == (kind, "Your tree?", "Pick well")
    assert (found.required, found.section) == (True, "application")
    assert [choice.label for choice in found.choices] == choices
    assert len({choice.id for choice in found.choices}) == len(choices)


async def test_a_choice_keeps_its_id_wherever_it_stands(settings: Settings) -> None:
    ids = []
    for order in (("Oak", "Elm"), ("Elm", "Oak")):
        card = section("Trees", asked("Your tree?", menu(f"{CARD}[field0]", order)))
        found = (await questions(settings, card))[f"{CARD}[field0]"]
        ids.append({choice.label: choice.id for choice in found.choices})

    assert ids[0] == ids[1]


async def test_a_choice_can_be_a_long_sentence(settings: Settings) -> None:
    words = "I have read all of this. " * 20
    card = section("Terms", asked("Do you agree?", boxes(f"{CARD}[field0]", (words,))))

    [choice] = (await questions(settings, card))[f"{CARD}[field0]"].choices

    assert choice.label == words.strip()


async def test_what_is_about_the_person_and_what_they_agree_to_is_told_apart(
    settings: Settings,
) -> None:
    survey = section(
        "Survey",
        asked("Your age?", boxes(f"{SURVEY}[field0]", ("18-24", "25-34"))),
        words="Answering is optional.",
    )
    veteran = section("U.S.", asked("Veteran status", menu("eeo[veteran]", ("Yes", "No", "Pass"))))

    form, _ = await read(settings, application_page(PRONOUNS, survey, veteran, CONSENT, COMMENTS))

    found = {one.id: (one.section, one.kind, one.label, one.required) for one in form.questions[6:]}
    assert found == {
        "pronouns": ("demographic", "multiple_choice", "Pronouns", False),
        f"{SURVEY}[field0]": ("demographic", "single_choice", "Your age?", False),
        "eeo[veteran]": ("compliance", "single_choice", "Veteran status", False),
        "consent[marketing]": (
            "consent",
            "consent",
            "Acme may write to me about other jobs",
            False,
        ),
        "comments": ("application", "long_text", "Additional information", False),
    }
    [pronouns] = [one for one in form.questions if one.id == "pronouns"]
    assert [(one.label, one.takes_free_text) for one in pronouns.choices] == [
        ("She/her", False),
        ("They/them", False),
        ("Custom", True),
    ]
    assert form.questions[-1].description == "Add a cover letter."
    assert form.notices == (
        FormNotice(section="application", heading="Survey", text="Answering is optional."),
    )


async def test_a_survey_that_the_page_does_not_show_yet_keeps_nobody_from_applying(
    settings: Settings,
) -> None:
    chooses = asked("Your country?", '<select class="candidate-location"><option>US</select>')
    survey = section("Survey", asked("Your age?", line(f"{SURVEY}[field0]")), more="hidden")

    form, _ = await read(settings, application_page(section("Survey", chooses), survey))

    assert len(form.questions) == 6
    [unasked] = form.unreadable
    assert (unasked.label, unasked.required) == ("Your age?", False)


@pytest.mark.parametrize(
    ("part", "label", "required"),
    [
        (asked("When?", line("a", kind="date"), required=True), "When?", True),
        (asked("From, to", line("a") + line("b")), "From, to", False),
        (asked("Unnamed", '<input type="text">', required=True), "Unnamed", True),
        (asked("Nothing to choose", menu("a", ()), required=True), "Nothing to choose", True),
        (asked("Twice", boxes("a", ("Oak", "Oak"))), "Twice", False),
        (asked("Your name again", line("name")), "Your name again", False),
        (line("stray"), None, None),
    ],
)
async def test_what_cannot_be_answered_here_is_told(
    settings: Settings, part: str, label: str | None, required: bool | None
) -> None:
    form, _ = await read(settings, application_page(part))

    told = [(one.label, one.required) for one in form.unreadable]
    told += [(one.label, one.required) for one in form.questions if one.kind == "unsupported"]
    assert told == [(label, required)]
    assert len(form.questions) - (form.unreadable == ()) == 6


@pytest.mark.parametrize("job_id", ["", "42", f"{JOB_ID}/..", JOB_ID.upper(), f"{JOB_ID}\n"])
async def test_an_unsafe_job_id_is_refused(settings: Settings, job_id: str) -> None:
    with pytest.raises(JobIdInvalidError):
        await read(settings, application_page(), job_id=job_id)


async def test_an_unsafe_board_name_is_refused(settings: Settings) -> None:
    board = JobBoardAddress(platform="lever", name="a b", region="global")
    with pytest.raises(BoardNameInvalidError):
        await read(settings, application_page(), board)


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx2.Response(404), JobNotFoundError),
        (httpx2.Response(503), BoardUnavailableError),
        (httpx2.Response(200, text="<p>Hello</p>"), FeedResponseInvalidError),
        (httpx2.Response(200, content=b"\xff\x00\xfe"), FeedResponseInvalidError),
    ],
)
async def test_a_page_without_a_form_is_a_failure(
    settings: Settings, response: httpx2.Response, expected: type[Exception]
) -> None:
    with pytest.raises(expected):
        await read(settings, response)
