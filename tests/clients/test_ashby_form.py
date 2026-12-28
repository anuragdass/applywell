import json

import httpx2
import pytest
from pydantic import JsonValue

from applywell.clients.ashby import AshbyClient
from applywell.clients.job_feed import (
    BoardUnavailableError,
    FeedResponseInvalidError,
    JobIdInvalidError,
    JobNotFoundError,
)
from applywell.config import Settings
from applywell.schemas.application_forms import ApplicationForm, Question
from tests.practice_ashby import ACME, JOB_ID, Json, answer, entry, options, section


async def read(
    settings: Settings, said: JsonValue | httpx2.Response, job_id: str = JOB_ID
) -> tuple[ApplicationForm, list[httpx2.Request]]:
    requests: list[httpx2.Request] = []
    response = said if isinstance(said, httpx2.Response) else httpx2.Response(200, json=said)

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return response

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        return await AshbyClient(http, settings).read_application_form(ACME, job_id), requests


async def questions(settings: Settings, *entries: Json) -> dict[str, Question]:
    form, _ = await read(settings, answer(section(*entries)))
    assert form.unreadable == ()
    return {question.id: question for question in form.questions}


async def test_the_form_is_asked_for_without_changing_anything(settings: Settings) -> None:
    _, [request] = await read(settings, answer())

    asked = json.loads(request.content)
    assert request.method == "POST"
    assert str(request.url) == "https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobPosting"
    assert asked["variables"] == {
        "organizationHostedJobsPageName": "acme",
        "jobPostingId": JOB_ID,
    }
    assert asked["query"].strip().startswith("query ApiJobPosting(")
    assert "mutation" not in asked["query"]


async def test_the_fields_that_every_form_has(settings: Settings) -> None:
    form, _ = await read(settings, answer())

    assert (form.platform, form.board, form.job_id) == ("ashby", "acme", JOB_ID)
    assert form.unreadable == ()
    assert form.notices == ()
    assert [(one.id, one.kind, one.label, one.required) for one in form.questions] == [
        ("_systemfield_name", "short_text", "Full Name", True),
        ("_systemfield_email", "short_text", "Email", True),
        ("7a10", "short_text", "Phone", False),
        ("_systemfield_location", "location", "Location", False),
        ("_systemfield_resume", "file", "Resume", True),
    ]


@pytest.mark.parametrize(
    ("kind", "read_as"),
    [
        ("Url", "short_text"),
        ("LongText", "long_text"),
        ("Number", "number"),
        ("Date", "date"),
        ("Boolean", "yes_no"),
    ],
)
async def test_a_question_keeps_its_kind_words_and_hint(
    settings: Settings, kind: str, read_as: str
) -> None:
    asked = entry("a1", " How so?\u00a0", kind, required=True) | {
        "descriptionHtml": "<p>In <b>short</b></p>"
    }

    question = (await questions(settings, asked))["a1"]

    assert (question.kind, question.label, question.required) == (read_as, "How so?", True)
    assert question.description == "In short"
    assert question.section == "application"


async def test_what_is_offered_can_be_chosen(settings: Settings) -> None:
    found = await questions(
        settings,
        entry("one", "Where?", "ValueSelect", more=options("Here", "There")),
        entry("sure", "Sure?", "ValueSelect", more=options("Yes", "No")),
        entry("many", "Which?", "MultiValueSelect", more=options("A", "B" * 300)),
        entry("said", "Agreed?", "Boolean"),
    )

    assert {name: one.kind for name, one in found.items() if one.choices} == {
        "one": "single_choice",
        "sure": "yes_no",
        "many": "multiple_choice",
        "said": "yes_no",
    }
    assert [one.label for one in found["one"].choices] == ["Here", "There"]
    assert [one.label for one in found["many"].choices] == ["A", "B" * 300]
    assert [one.label for one in found["said"].choices] == ["Yes", "No"]


@pytest.mark.parametrize(
    ("types", "only_country"), [(["Country"], True), (["City", "Country"], False), ([], False)]
)
async def test_a_place_can_ask_for_the_country_alone(
    settings: Settings, types: list[JsonValue], only_country: bool
) -> None:
    asked = entry("home", "Location", "Location", more={"locationTypes": types})

    assert (await questions(settings, asked))["home"].only_country is only_country


async def test_a_survey_asks_about_the_person(settings: Settings) -> None:
    survey = section(
        entry("_systemfield_eeoc_gender", "Gender", "ValueSelect", more=options("Woman", "Man")),
        entry("c9", "Veteran status", "ValueSelect", more=options("I am", "I am not")),
        title="Equal opportunity",
        about="<p>This is voluntary.</p>",
    )

    form, _ = await read(settings, answer(surveys=(survey,)))

    assert {one.id: one.section for one in form.questions[-2:]} == {
        "_systemfield_eeoc_gender": "compliance",
        "c9": "demographic",
    }
    [notice] = form.notices
    assert (notice.heading, notice.text) == ("Equal opportunity", "This is voluntary.")


async def test_messages_to_a_phone_need_a_yes_of_their_own(settings: Settings) -> None:
    asks: Json = {"shouldAskForTextingConsent": True, "shouldAskForWhatsAppConsent": True}

    form, _ = await read(settings, answer(more=asks))

    sms, whatsapp = form.questions[-2:]
    assert (sms.id, whatsapp.id) == ("smsConsent", "whatsAppConsent")
    assert all(
        (one.kind, one.section, one.required) == ("yes_no", "consent", False)
        for one in (sms, whatsapp)
    )
    assert "Acme Inc." in sms.label


async def test_what_the_employer_says_beside_the_form_is_kept(settings: Settings) -> None:
    says: Json = {
        "applicationLimitCalloutHtml": "<p>Two applications in 90 days.</p>",
        "automatedProcessingLegalNotice": {
            "automatedProcessingLegalNoticeHtml": "<p>A program reads this first.</p>"
        },
    }

    form, _ = await read(settings, answer(more=says))

    assert [one.text for one in form.notices] == [
        "Two applications in 90 days.",
        "A program reads this first.",
    ]


async def test_what_is_not_shown_is_not_asked(settings: Settings) -> None:
    off = entry("off", "Old", "String", more={"isDeactivated": True})
    unseen = entry("unseen", "Unseen", "String") | {"isHidden": True}

    form, _ = await read(
        settings,
        answer(section(off, unseen), section(entry("within", "Within", "String"), hidden=True)),
    )

    assert {one.id: one.kind for one in form.questions[-3:]} == dict.fromkeys(
        ("off", "unseen", "within"), "hidden"
    )


async def test_a_question_of_an_unknown_kind_is_named(settings: Settings) -> None:
    [question] = (
        one
        for one in (await questions(settings, entry("s", "Rate it", "Score"))).values()
        if one.id == "s"
    )

    assert (question.kind, question.raw_type) == ("unsupported", "Score")


@pytest.mark.parametrize(
    ("broken", "field_id", "required"),
    [
        (entry("e", "Which?", "ValueSelect", required=True), "e", True),
        (entry("_systemfield_name", "Again", "String"), "_systemfield_name", False),
        ({"field": {"title": "No type"}}, None, None),
        ("not a question", None, None),
    ],
)
async def test_what_cannot_be_read_is_never_passed_over(
    settings: Settings, broken: JsonValue, field_id: str | None, required: bool | None
) -> None:
    form, _ = await read(settings, answer(section(broken)))

    [unreadable] = form.unreadable
    assert (unreadable.id, unreadable.required) == (field_id, required)


async def test_a_job_that_is_gone_is_told_apart(settings: Settings) -> None:
    with pytest.raises(JobNotFoundError):
        await read(settings, {"data": {"jobPosting": None}})


@pytest.mark.parametrize(
    "said", [{}, [], {"data": None, "errors": [{"message": "no"}]}, "<html>", {"data": {}}]
)
async def test_an_answer_that_holds_no_form_is_refused(settings: Settings, said: JsonValue) -> None:
    with pytest.raises(FeedResponseInvalidError):
        await read(settings, said)


async def test_a_server_in_trouble_is_asked_again_later(settings: Settings) -> None:
    with pytest.raises(BoardUnavailableError) as refused:
        await read(settings, httpx2.Response(429, headers={"Retry-After": "30"}))

    assert refused.value.retry_after_seconds == 30


async def test_an_id_that_is_none_is_never_sent(settings: Settings) -> None:
    with pytest.raises(JobIdInvalidError):
        await read(settings, answer(), job_id="../../etc")
