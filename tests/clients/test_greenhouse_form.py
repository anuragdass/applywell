import asyncio
import html
import json
from collections.abc import AsyncGenerator, Callable

import httpx2
import pytest
from pydantic import JsonValue, ValidationError

from applywell.clients.greenhouse import GreenhouseClient
from applywell.clients.job_feed import (
    BoardNameInvalidError,
    BoardNotFoundError,
    BoardUnavailableError,
    FeedResponseInvalidError,
    JobFeedError,
    JobIdInvalidError,
    JobNotFoundError,
)
from applywell.config import Settings
from applywell.schemas.application_forms import AnswerField, ApplicationForm, Choice
from applywell.schemas.job_boards import JobBoardAddress

type Handler = Callable[[httpx2.Request], httpx2.Response]
type Payload = dict[str, JsonValue]


def field(name: str, kind: str = "input_text", *values: tuple[int | str, str]) -> Payload:
    return {
        "name": name,
        "type": kind,
        "values": [{"value": value, "label": label} for value, label in values],
    }


def question(label: str, *fields: Payload, required: bool = False, **changes: JsonValue) -> Payload:
    item: Payload = {
        "label": label,
        "required": required,
        "description": None,
        "fields": list(fields),
    }
    return {**item, **changes}


def demographic(question_id: int, kind: str = "multi_value_single_select") -> Payload:
    return {
        "id": question_id,
        "label": "Which group do you garden with?",
        "required": False,
        "type": kind,
        "answer_options": [
            {"id": 1, "label": "Roses", "free_form": False, "decline_to_answer": False},
            {"id": 2, "label": "Something else", "free_form": True, "decline_to_answer": False},
            {"id": 3, "label": "Rather not say", "free_form": False, "decline_to_answer": True},
        ],
    }


def application(*questions: JsonValue, **changes: JsonValue) -> Payload:
    return {"id": 101, "title": "Gardener", "questions": list(questions), **changes}


def answer(payload: Payload) -> Handler:
    return lambda request: httpx2.Response(200, json=payload)


async def read(
    settings: Settings, handler: Handler, board: str = "example-orchard", job_id: str = "101"
) -> ApplicationForm:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        return await GreenhouseClient(http, settings).read_application_form(
            JobBoardAddress(platform="greenhouse", name=board), job_id
        )


async def test_the_job_is_asked_for_with_its_questions(settings: Settings) -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return answer(application())(request)

    form = await read(settings, handler)

    assert str(requests[0].url) == (
        "https://boards-api.greenhouse.io/v1/boards/example-orchard/jobs/101?questions=true"
    )
    assert form == ApplicationForm(
        platform="greenhouse",
        board="example-orchard",
        job_id="101",
        questions=(),
        notices=(),
        unreadable=(),
    )


async def test_every_section_becomes_ordered_questions(settings: Settings) -> None:
    payload = application(
        question("First name", field("first_name"), required=True),
        question(
            "CV",
            field("resume", "input_file"),
            field("resume_text", "textarea"),
            required=True,
        ),
        question(
            "Tools you use",
            field("question_1[]", "multi_value_multi_select", (7, "Spade"), ("x9", "Rake")),
        ),
        location_questions=[
            question("Longitude", field("longitude", "input_hidden"), required=True),
            question("Where do you live?", field("location"), required=True),
        ],
        education="education_required",
        employment="employment_optional",
        compliance=[
            {
                "type": "eeoc",
                "description": html.escape("<p>Answering is <b>voluntary</b>.</p>"),
                "questions": [
                    question(
                        "VeteranStatus",
                        field("veteran_status", "multi_value_single_select", ("1", "No")),
                    )
                ],
            }
        ],
        demographic_questions={
            "header": "About you",
            "description": "<p>Optional.</p>",
            "questions": [
                demographic(55) | {"required": True, "description": "<p>Pick <b>one</b>.</p>"},
                demographic(56, "multi_value_multi_select") | {"required": None},
            ],
        },
        data_compliance=[{"type": "gdpr", "requires_consent": True, "retention_period": 30}],
        ai_disclaimer="<p>A computer reads this.</p>",
    )

    form = await read(settings, answer(payload))

    assert [(q.section, q.id, q.kind, q.required) for q in form.questions] == [
        ("application", "first_name", "short_text", True),
        ("application", "resume", "file", True),
        ("application", "question_1[]", "multiple_choice", False),
        ("location", "longitude", "hidden", True),
        ("location", "location", "location", True),
        ("education", "educations", "education_history", True),
        ("employment", "employments", "employment_history", False),
        ("compliance", "veteran_status", "single_choice", False),
        ("demographic", "55", "single_choice", True),
        ("demographic", "56", "multiple_choice", False),
        ("consent", "gdpr_consent_given", "consent", True),
    ]
    assert form.questions[1].alternatives == (AnswerField(id="resume_text", kind="long_text"),)
    assert form.questions[2].choices == (
        Choice(id="7", label="Spade"),
        Choice(id="x9", label="Rake"),
    )
    assert form.questions[8].choices == (
        Choice(id="1", label="Roses"),
        Choice(id="2", label="Something else", takes_free_text=True),
        Choice(id="3", label="Rather not say", declines_to_answer=True),
    )
    assert [q.description for q in form.questions[8:10]] == ["Pick one.", ""]
    assert form.questions[-1].retention_days == 30
    assert [(n.section, n.heading, n.text) for n in form.notices] == [
        ("compliance", None, "Answering is voluntary."),
        ("demographic", "About you", "Optional."),
        ("application", None, "A computer reads this."),
    ]
    assert form.unreadable == ()


@pytest.mark.parametrize(
    ("labels", "kind"),
    [
        (("Yes", "No"), "yes_no"),
        ((" no ", "YES"), "yes_no"),
        (("Yes, I can", "No, I cannot"), "single_choice"),
        (("Yes", "Yes"), "single_choice"),
    ],
)
async def test_only_a_plain_yes_and_no_is_a_yes_no_question(
    settings: Settings, labels: tuple[str, str], kind: str
) -> None:
    values = field("question_1", "multi_value_single_select", (1, labels[0]), (0, labels[1]))

    form = await read(settings, answer(application(question("Sure?", values))))

    assert form.questions[0].kind == kind
    assert [choice.id for choice in form.questions[0].choices] == ["1", "0"]


async def test_html_and_stray_space_are_removed_and_empty_labels_stay(
    settings: Settings,
) -> None:
    payload = application(
        question(
            "  Why&nbsp;<em>here</em>?\n",
            field("question_1"),
            description="<p>In &amp; out</p><ul><li>briefly</li></ul><script>x()</script>",
        ),
        question("", field("question_2")),
    )

    form = await read(settings, answer(payload))

    assert [(q.label, q.description) for q in form.questions] == [
        ("Why here?", "In & out\n\n- briefly"),
        ("", ""),
    ]


async def test_a_very_long_list_of_choices_is_kept(settings: Settings) -> None:
    countries = [(index, f"Country {index}") for index in range(5000)]
    values = field("question_1", "multi_value_single_select", *countries)

    form = await read(settings, answer(application(question("Country", values))))

    assert len(form.questions[0].choices) == 5000


async def test_an_unknown_field_type_stays_as_unsupported(settings: Settings) -> None:
    payload = application(
        question("Sign here", field("question_1", "input_signature"), required=True),
        question("Or upload", field("a", "input_file"), field("b", "input_video")),
        question("Odd values", {"name": "question_2", "type": "slider", "values": {"max": 9}}),
        demographic_questions={"questions": [demographic(9, "ranking")]},
    )

    form = await read(settings, answer(payload))

    signature, upload, slider, ranking = form.questions
    assert (signature.label, signature.required, signature.kind, signature.raw_type) == (
        "Sign here",
        True,
        "unsupported",
        "input_signature",
    )
    assert upload.alternatives == (AnswerField(id="b", kind="unsupported", raw_type="input_video"),)
    assert (slider.kind, slider.raw_type) == ("unsupported", "slider")
    assert (ranking.id, ranking.kind, ranking.raw_type) == ("9", "unsupported", "ranking")


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"required": None}, "required: "),
        (
            {"fields": [field("bad", "multi_value_single_select", (1, "A"), (1, "B"))]},
            "share an id",
        ),
        (
            {"fields": [field("bad", "multi_value_single_select", (1, "A"), (2, "<Other>"))]},
            "a choice label would be lost",
        ),
        ({"label": None}, "label: "),
        ({"fields": []}, "fields: "),
        ({"fields": None}, "fields: "),
        ({"fields": [field("bad", "multi_value_single_select")]}, "question: "),
        ({"fields": [field("bad", "multi_value_single_select", (True, "x"))]}, "0.value"),
        ({"fields": [field("bad", "t" * 500_001)]}, "raw_type: "),
        ({"description": "&#" + "1" * 5000 + ";"}, "content: "),
    ],
)
async def test_a_bad_question_is_reported_and_the_others_are_kept(
    settings: Settings, changes: Payload, reason: str
) -> None:
    broken = question("Broken", field("bad"), required=True) | changes
    payload = application(
        question("Before", field("a")), broken, question("After", field("b")), "not a question"
    )

    form = await read(settings, answer(payload))

    assert [q.id for q in form.questions] == ["a", "b"]
    first, second = form.unreadable
    assert first.section == "application"
    assert reason in first.reason
    assert first.label == (None if "label" in changes else "Broken")
    assert first.required == (None if "required" in changes else True)
    assert first.id == (None if changes.get("fields", True) in ([], None) else "bad")
    assert (second.id, second.label, second.required) == (None, None, None)


async def test_a_repeated_field_name_keeps_the_first_and_reports_the_other(
    settings: Settings,
) -> None:
    payload = application(
        question("First", field("question_1")),
        question("Again", field("question_1"), required=True),
        question("Twice within", field("c", "input_file"), field("c", "textarea")),
        question("Hidden behind", field("d"), field("question_1")),
    )

    form = await read(settings, answer(payload))

    assert [q.label for q in form.questions] == ["First"]
    assert [(u.id, u.label, u.required) for u in form.unreadable] == [
        ("question_1", "Again", True),
        ("c", "Twice within", False),
        ("d", "Hidden behind", False),
    ]


async def test_a_bad_demographic_question_is_reported(settings: Settings) -> None:
    broken = demographic(8) | {"answer_options": None}
    payload = application(demographic_questions={"questions": [broken, demographic(9)]})

    form = await read(settings, answer(payload))

    assert [q.id for q in form.questions] == ["9"]
    [unreadable] = form.unreadable
    assert (unreadable.section, unreadable.id, unreadable.required) == ("demographic", "8", False)


async def test_an_unreadable_section_text_is_reported_and_its_questions_are_kept(
    settings: Settings,
) -> None:
    block: Payload = {
        "description": "&#" + "1" * 5000 + ";",
        "questions": [question("Gender", field("gender"))],
    }

    form = await read(settings, answer(application(compliance=[block])))

    assert [q.id for q in form.questions] == ["gender"]
    assert form.notices == ()
    [unreadable] = form.unreadable
    assert (unreadable.section, unreadable.id, unreadable.label) == ("compliance", None, None)


@pytest.mark.parametrize(
    "rules",
    [
        {"data_compliance": [{"type": "ccpa", "requires_sale_consent": True}]},
        {"compliance": [{"type": "new", "questions": None, "items": [field("a")]}]},
        {"security_questions": [question("Clearance?", field("clearance"), required=True)]},
        {"extra_section": {"questions": []}},
        {"military": "military_required"},
        {"military": "military_optional"},
        {"screening_questions": [demographic(7) | {"required": True}]},
        {"compliance": [{"type": "new", "questions": [], "needs_signature": True}]},
    ],
)
async def test_a_part_of_the_form_that_is_not_known_is_reported(
    settings: Settings, rules: Payload
) -> None:
    form = await read(settings, answer(application(question("Kept", field("a")), **rules)))

    assert [q.id for q in form.questions] == ["a"]
    [unreadable] = form.unreadable
    assert unreadable.reason.endswith("a part of the form that is not known")


async def test_a_reason_can_always_be_stored(settings: Settings) -> None:
    form = await read(settings, answer(application(**{"odd\x00part": "odd_required"})))

    [unreadable] = form.unreadable
    assert unreadable.reason == "odd\ufffdpart: a part of the form that is not known"


async def test_harmless_extra_data_does_not_block(settings: Settings) -> None:
    payload = application(
        offices=[{"id": 1, "name": "Lisbon", "child_ids": []}],
        departments=[],
        metadata=[{"id": 2, "name": "Team", "value": None, "value_type": "short_text"}],
        pay_input_ranges=[{"min_cents": 1, "title": "Range"}],
        location={"name": "Lisbon"},
        content="<p>Grow.</p>",
        application_deadline=None,
        compliance=[
            {
                "type": "eeoc",
                "description": None,
                "questions": [],
                "footer": "",
                "new_flag": False,
                "new_count": 0,
            }
        ],
        data_compliance=[{"type": "gdpr", "requires_sale_consent": False, "region": "eu"}],
    )

    form = await read(settings, answer(payload))

    assert form.unreadable == ()


async def test_an_unknown_history_setting_is_reported_not_guessed(settings: Settings) -> None:
    form = await read(settings, answer(application(education="education_sometimes")))

    assert form.questions == ()
    [unreadable] = form.unreadable
    assert (unreadable.section, unreadable.id, unreadable.required) == (
        "education",
        "educations",
        None,
    )


@pytest.mark.parametrize(
    ("rules", "consents"),
    [
        ({}, []),
        ({"requires_consent": True}, [("gdpr_consent_given", True)]),
        (
            {
                "requires_consent": True,
                "requires_processing_consent": True,
                "requires_retention_consent": True,
            },
            [("gdpr_processing_consent_given", True), ("gdpr_retention_consent_given", True)],
        ),
        (
            {"requires_consent": True, "requires_retention_consent": True},
            [("gdpr_retention_consent_given", True)],
        ),
        (
            {"demographic_data_consent_applies": True},
            [("gdpr_demographic_data_consent_given", False)],
        ),
    ],
)
async def test_the_consents_the_employer_needs_are_questions(
    settings: Settings, rules: Payload, consents: list[tuple[str, bool]]
) -> None:
    form = await read(settings, answer(application(data_compliance=[{"type": "gdpr", **rules}])))

    assert [(q.id, q.required) for q in form.questions] == consents
    assert all("Applywell's summary" in q.description for q in form.questions)
    assert all(
        ("answer any demographic question" in q.description) != q.required for q in form.questions
    )


@pytest.mark.parametrize(
    "job_id", ["", "abc", "1/2", "../1", "1?x=1", "-1", "1\n", "\u0661", "1" * 19, "0", "0101"]
)
async def test_a_job_id_that_is_not_a_number_is_refused_before_any_request(
    settings: Settings, job_id: str
) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        pytest.fail("a request was sent")

    with pytest.raises(JobIdInvalidError):
        await read(settings, handler, job_id=job_id)


async def test_an_unsafe_board_name_is_refused(settings: Settings) -> None:
    with pytest.raises(BoardNameInvalidError):
        await read(settings, answer(application()), board="a.b")


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx2.Response(404), JobNotFoundError),
        (httpx2.Response(429, headers={"Retry-After": "30"}), BoardUnavailableError),
        (httpx2.Response(200, content=b"<html>"), FeedResponseInvalidError),
        (httpx2.Response(200, json={"id": 101}), FeedResponseInvalidError),
        (httpx2.Response(200, json=application(data_compliance=[1])), FeedResponseInvalidError),
        (
            httpx2.Response(200, json=application(data_compliance=[{"retention_period": -1}])),
            FeedResponseInvalidError,
        ),
        (httpx2.Response(200, json=application(id=102)), FeedResponseInvalidError),
    ],
)
async def test_a_failed_read_gives_a_named_error(
    settings: Settings, response: httpx2.Response, expected: type[JobFeedError]
) -> None:
    with pytest.raises(expected) as raised:
        await read(settings, lambda request: response)

    assert not isinstance(raised.value, BoardNotFoundError)
    if isinstance(raised.value, BoardUnavailableError):
        assert raised.value.retry_after_seconds == 30


async def test_a_slow_response_is_cut_off(settings: Settings) -> None:
    async def trickle() -> AsyncGenerator[bytes]:
        while True:
            yield b" "
            await asyncio.sleep(0.01)

    quick = settings.model_copy(update={"application_form_timeout_seconds": 0.2})

    async with asyncio.timeout(5):
        with pytest.raises(BoardUnavailableError):
            await read(quick, lambda request: httpx2.Response(200, content=trickle()))


async def test_an_oversized_response_is_refused(settings: Settings) -> None:
    body = json.dumps(application(question("Long", field("a")))).encode()
    small = settings.model_copy(update={"application_form_max_response_bytes": len(body) - 1})

    with pytest.raises(FeedResponseInvalidError, match="bytes"):
        await read(small, lambda request: httpx2.Response(200, content=body))


def test_an_unsupported_field_must_name_its_type() -> None:
    with pytest.raises(ValidationError, match="raw type"):
        AnswerField(id="a", kind="unsupported")
