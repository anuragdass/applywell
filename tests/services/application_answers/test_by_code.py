import pytest

from applywell.schemas.application_answers import (
    Answered,
    AnswerValue,
    ChoiceAnswer,
    ForTheModel,
    ForThePerson,
    HistoryAnswer,
    LeftEmpty,
    QuestionOutcome,
    ResumeAnswer,
    TextAnswer,
)
from applywell.schemas.application_forms import AnswerKind, Choice, Question
from applywell.schemas.career import Education, Job, Link
from applywell.schemas.profile import ConfirmedFact, FullName, Phone, Residence, WorkEligibility
from applywell.services.application_answers import Applicant, JobAsked, answer_by_code
from tests.services.application_answers.asking import applicant, asked, fact, form

US_JOB = JobAsked("Example Orchard", "us")
NAME = fact(FullName(name="Robin Sample"))
PHONE = fact(Phone(number="+12025550123"))
HOME = fact(Residence(city="Austin", region="Texas", country="US"))
LINKEDIN = fact(Link(link_kind="linkedin", url="https://linkedin.com/in/robin-sample"))
STUDY = fact(Education(institution="Hillside College", degree="BSc", level="bachelor"))
WORK = fact(Job(employer="Example Farm", title="Gardener"))
PRESENT = fact(Job(employer="Example Mill", title="Miller", current=True))


def settle(question: Question, person: Applicant) -> QuestionOutcome:
    [outcome] = answer_by_code(form(question), person, US_JOB)
    return outcome


@pytest.mark.parametrize(
    ("question", "source", "value"),
    [
        (asked("Full name", field="name"), NAME, TextAnswer(text="Robin Sample")),
        (asked("Phone", field="phone"), PHONE, TextAnswer(text="+12025550123")),
        (
            asked("Location", field="location"),
            HOME,
            TextAnswer(text="Austin, Texas, United States"),
        ),
        (
            asked("Where do you live?", "location", field="location"),
            HOME,
            TextAnswer(text="Austin, Texas, United States"),
        ),
        (asked("Full Name", field="_systemfield_name"), NAME, TextAnswer(text="Robin Sample")),
        (asked("Phone Number", field="7a10-22"), PHONE, TextAnswer(text="+12025550123")),
        (
            asked("Where are you?", "location", field="_systemfield_location"),
            HOME,
            TextAnswer(text="Austin, Texas, United States"),
        ),
        (
            asked("Location", "location", field="_systemfield_location").model_copy(
                update={"only_country": True}
            ),
            HOME,
            TextAnswer(text="United States"),
        ),
        (
            asked("LinkedIn Profile:"),
            LINKEDIN,
            TextAnswer(text="https://linkedin.com/in/robin-sample"),
        ),
        (
            asked("Education", "education_history", field="educations"),
            STUDY,
            HistoryAnswer(fact_ids=(STUDY.id,)),
        ),
        (
            asked("Employment", "employment_history", field="employments"),
            WORK,
            HistoryAnswer(fact_ids=(WORK.id,)),
        ),
    ],
)
@pytest.mark.parametrize("required", [True, False])
def test_a_standard_field_is_copied_from_the_profile_with_its_source(
    question: Question, source: ConfirmedFact, value: AnswerValue, *, required: bool
) -> None:
    question = question.model_copy(update={"required": required})
    everything = applicant(NAME, PHONE, HOME, LINKEDIN, STUDY, WORK)

    assert settle(question, everything) == Answered(
        question_id=question.id, value=value, origin="profile", fact_ids=(source.id,)
    )
    without = applicant(*(one for one in everything.facts if one is not source))
    missing = settle(question, without)
    assert missing == (
        ForThePerson(question_id=question.id) if required else LeftEmpty(question_id=question.id)
    )


def test_the_email_and_the_resume_come_from_the_account() -> None:
    outcomes = answer_by_code(
        form(
            asked("Email", field="email"),
            asked("Resume/CV", "file", field="resume"),
            asked("Cover Letter", "file", field="cover_letter", required=False),
        ),
        applicant(),
        US_JOB,
    )

    assert outcomes == (
        Answered(question_id="email", value=TextAnswer(text="robin@example.com"), origin="account"),
        Answered(question_id="resume", value=ResumeAnswer(), origin="resume"),
        LeftEmpty(question_id="cover_letter"),
    )


@pytest.mark.parametrize(
    ("person", "accepted"), [(applicant(resume=None), ()), (applicant(resume="docx"), (".pdf",))]
)
def test_a_resume_that_cannot_be_sent_is_for_the_person(
    person: Applicant, accepted: tuple[str, ...]
) -> None:
    question = asked("Resume", "file", field="resume").model_copy(
        update={"accepted_file_types": accepted}
    )

    assert settle(question, person) == ForThePerson(question_id="resume")
    fitting = applicant(resume="pdf")
    assert isinstance(settle(question, fitting), Answered)


@pytest.mark.parametrize("required", [True, False])
def test_studies_wait_until_the_person_has_said_the_level_of_each_degree(*, required: bool) -> None:
    question = asked("Education", "education_history", required=required)
    school = fact(Education(institution="Night School"))
    unsaid = fact(Education(institution="Hillside College", degree="B.Tech"))

    assert isinstance(settle(question, applicant(STUDY, school)), Answered)
    assert settle(question, applicant(STUDY, unsaid)) == ForThePerson(question_id="question_1")


@pytest.mark.parametrize(
    "name", ["Robin", "Robin Sample", "S. Robin", "Dr. Robin", "Sample, Robin", "SAMPLE Robin"]
)
def test_which_word_of_a_name_is_which_is_not_guessed(name: str) -> None:
    person = applicant(fact(FullName(name=name)))

    for field in ("first_name", "last_name"):
        assert settle(asked("Name", field=field), person) == ForThePerson(question_id=field)


@pytest.mark.parametrize(
    "label",
    [
        "LinkedIn Profile, if available",
        "LinkedIn (optional)",
        "LinkedIn URL *(required)*",
        "Link to your LinkedIn profile",
        "Please enter your LinkedIn profile URL",
        "LinkedIn Profile (please write N/A if you do not have one)",
        "Your LinkedIn, if you have one",
    ],
)
def test_what_a_label_says_about_a_link_does_not_hide_it(label: str) -> None:
    outcome = settle(asked(label), applicant(LINKEDIN))

    assert outcome == Answered(
        question_id="question_1",
        value=TextAnswer(text="https://linkedin.com/in/robin-sample"),
        origin="profile",
        fact_ids=(LINKEDIN.id,),
    )


@pytest.mark.parametrize("label", ["LinkedIn", "LinkedIn Profile, if available", "Mobile"])
def test_a_long_field_gets_the_same_copy_as_a_short_one(label: str) -> None:
    person = applicant(LINKEDIN, PHONE)

    long, short = (settle(asked(label, kind), person) for kind in ("long_text", "short_text"))

    assert isinstance(long, Answered)
    assert long == short


@pytest.mark.parametrize("label", ["GitHub (optional)", "Mobile"])
def test_a_choice_is_not_mistaken_for_a_link_or_a_phone(label: str) -> None:
    assert settle(asked(label, "yes_no"), applicant()) == ForTheModel(question_id="question_1")


@pytest.mark.parametrize("label", ["Website / Portfolio", "Portfolio (if applicable)"])
def test_a_portfolio_is_known_by_its_names(label: str) -> None:
    site = fact(Link(link_kind="portfolio", url="https://robin.example.com"))

    assert isinstance(settle(asked(label), applicant(site)), Answered)


@pytest.mark.parametrize("label", ["Mobile", "Phone number (optional)", "Your mobile phone"])
def test_a_phone_is_known_by_its_names(label: str) -> None:
    assert isinstance(settle(asked(label), applicant(PHONE)), Answered)


@pytest.mark.parametrize(
    "label",
    [
        "Company website",
        "Website or GitHub",
        "LinkedIn URL or personal website",
        "Professional Profile (LinkedIn, Github, Website, etc)",
        "Link to your manager's LinkedIn profile",
        "If available, who is your LinkedIn contact?",
        "Emergency phone number",
    ],
)
def test_a_label_that_asks_for_something_else_gets_no_link(label: str) -> None:
    person = applicant(LINKEDIN, PHONE, fact(Link(link_kind="portfolio", url="https://r.example")))

    assert not isinstance(settle(asked(label), person), Answered)


def test_one_of_several_links_is_not_picked_by_code() -> None:
    other = fact(Link(link_kind="linkedin", url="https://linkedin.com/in/another"))

    outcome = settle(asked("LinkedIn"), applicant(LINKEDIN, other))

    assert outcome == ForThePerson(question_id="question_1")


@pytest.mark.parametrize(
    "kind", ["short_text", "long_text", "single_choice", "multiple_choice", "yes_no"]
)
@pytest.mark.parametrize("required", [True, False])
def test_a_question_about_the_work_goes_to_the_model(kind: AnswerKind, *, required: bool) -> None:
    question = Question(
        id="question_1",
        kind=kind,
        label="Have you looked after an orchard?",
        required=required,
        section="application",
        choices=(Choice(id="1", label="Yes"), Choice(id="0", label="No")),
    )

    assert settle(question, applicant()) == ForTheModel(question_id="question_1")


@pytest.mark.parametrize(
    ("question", "topic"),
    [
        (asked("What is your current salary?"), "pay"),
        (asked("Gender"), "identity"),
        (asked("Let the employer keep your data", "consent"), None),
        (asked("Work sample", "file"), None),
        (asked("Draw a tree", "unsupported"), None),
        (asked("Preferred First Name", field="preferred_name"), None),
    ],
)
def test_the_person_is_asked_only_for_what_is_required(
    question: Question, topic: str | None
) -> None:
    outcome = settle(question, applicant())
    assert isinstance(outcome, ForThePerson)
    assert outcome.topic == topic

    optional = question.model_copy(update={"required": False})
    assert settle(optional, applicant()) == LeftEmpty(question_id=question.id)


def test_a_hidden_field_is_left_to_the_form() -> None:
    hidden = asked("Latitude", "hidden", field="latitude")

    assert settle(hidden, applicant()) == LeftEmpty(question_id="latitude")


def test_a_plain_yes_or_no_about_work_permission_is_answered() -> None:
    stated = fact(WorkEligibility.for_market("us", authorized=True, needs_sponsorship=False))

    outcomes = answer_by_code(
        form(
            asked("Are you authorized to work in the US?", "yes_no"),
            asked("Will you now or in the future require sponsorship?", "yes_no", field="two"),
        ),
        applicant(stated),
        US_JOB,
    )

    assert [outcome.value for outcome in outcomes if isinstance(outcome, Answered)] == [
        ChoiceAnswer(choice_ids=("1",)),
        ChoiceAnswer(choice_ids=("0",)),
    ]
    assert all(
        isinstance(outcome, Answered) and outcome.fact_ids == (stated.id,) for outcome in outcomes
    )


def test_choices_that_claim_more_than_yes_or_no_are_for_the_person() -> None:
    stated = fact(WorkEligibility.for_market("us", authorized=True, needs_sponsorship=False))
    question = Question(
        id="question_1",
        kind="single_choice",
        label="Will you now or in the future require sponsorship?",
        required=True,
        section="application",
        choices=(Choice(id="1", label="Yes"), Choice(id="0", label="No, I am a citizen")),
    )

    assert settle(question, applicant(stated)) == ForThePerson(
        question_id="question_1", topic="work_permission"
    )


def test_a_missing_resume_is_asked_for_even_where_it_is_optional() -> None:
    question = asked("Resume", "file", field="resume", required=False)

    assert settle(question, applicant(resume=None)) == ForThePerson(question_id="resume")


def test_the_present_company_is_for_the_person_to_confirm() -> None:
    question = asked("Current company", field="org")

    assert settle(question, applicant(PRESENT)) == ForTheModel(question_id="org")


@pytest.mark.parametrize("field", ["urls[Twitter]", "urls[Other]", "comments"])
def test_an_extra_that_the_profile_does_not_hold_is_not_made_up(field: str) -> None:
    question = asked("Other website", field=field, required=False)

    assert settle(question, applicant(NAME)) == LeftEmpty(question_id=field)
