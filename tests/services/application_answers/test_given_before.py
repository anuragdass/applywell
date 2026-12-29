import hashlib

import pytest

from applywell.schemas.application_answers import (
    AgreedAnswer,
    Answered,
    ChoiceAnswer,
    ForTheModel,
    ForThePerson,
    GivenAnswer,
    GivenChoices,
    GivenText,
    LeftEmpty,
    PersonAnswer,
    QuestionOutcome,
    TextAnswer,
)
from applywell.schemas.application_forms import AnswerKind, Choice, Question, SectionKind
from applywell.services.application_answers import (
    JobAsked,
    answer_to_keep,
    question_key,
    recall_given,
)
from tests.services.application_answers.asking import asked, form

AMERICAN = JobAsked("Example Orchard", "us")
INDIAN = JobAsked("Example Meadow", "india")
SOMEWHERE = JobAsked("Example Orchard", None)


def choosing(label: str, *choices: str, kind: AnswerKind = "single_choice") -> Question:
    offered = tuple(Choice(id=f"{len(choices)}-{one}", label=one) for one in choices)
    return Question(
        id="question_9",
        kind=kind,
        label=label,
        required=True,
        section="application",
        choices=offered,
    )


def kept(question: Question, answer: PersonAnswer, job: JobAsked = AMERICAN) -> GivenAnswer:
    given = answer_to_keep(question, answer, job)
    assert given is not None
    return given


def recalled(
    question: Question, given: GivenAnswer, job: JobAsked = AMERICAN
) -> QuestionOutcome | None:
    [outcome] = recall_given(form(question), [ForThePerson(question_id=question.id)], [given], job)
    return outcome


@pytest.mark.parametrize(
    "label",
    [
        "Gender",
        "Are you at least 18 years of age?",
        "Current title",
        "What is your home zip code?",
        "Do you have a Juris Doctor (JD) degree?",
        "Are you authorized to work in the country for which you applied?",
        "Will you require Visa sponsorship?",
        "What are your salary expectations?",
        "Preferred name",
        "Pronouns",
        "Do you have a disability?",
        "Are you a protected veteran?",
        "Have you ever been convicted of a felony?",
        "Current CTC (in LPA)",
        "Expected salary",
        "Citizenship status",
        "Please enter your LinkedIn profile URL",
        "Which languages do you speak?",
        "Do you speak German?",
        "Do you have a valid driving licence?",
        "How many years of Python experience do you have?",
        "Do you have at least 5 years of experience with Python?",
        "Are you willing to travel up to 25% of the time?",
        "Are you able to work remotely?",
        "Current location",
        "Current company",
        "Current job title",
        "Notice period",
        "Are you 18 years of age or older?",
        "Are you authorized to work in the US?",
        "Are you fluent in English?",
        "Do you speak Mandarin?",
        "Do you have a bachelor's degree?",
        "Do you have a PMP certification?",
        "Do you have experience with Kubernetes and Docker?",
        "How many years of nursing experience do you have?",
        "Do you have experience with React?",
        "Do you have experience in accounting?",
        "Which state do you live in?",
        "What languages are you fluent in?",
        "Are you proficient in Excel?",
    ],
)
def test_a_question_about_the_person_is_the_same_everywhere(label: str) -> None:
    assert question_key(asked(label), AMERICAN)
    assert question_key(asked(label), AMERICAN) == question_key(
        asked(f" {label.upper()}*"), AMERICAN
    )


@pytest.mark.parametrize(
    "label",
    [
        "Why do you want to work at Example Orchard?",
        "Will you require Example Orchard's sponsorship?",
        "Why us?",
        "What excites you about this role?",
        "Have you ever worked for our company?",
        "Are you related to someone here?",
        "I agree to the privacy policy",
        "Do you plan to relocate?",
        "If yes, please explain",
        "If you selected other, write it down",
        "Do you have 5 years of relevant experience?",
        "How many years of related experience do you have?",
        "How many years of industry experience do you have?",
        "How many years of direct experience do you have?",
        "How many years of applicable experience do you have?",
        "Do you have comparable experience?",
        "Do you have experience in a related field?",
        "Do you have experience with all technologies listed?",
        "Do you have experience with competitors?",
        "Do you have experience with Kubernetes and the tools listed?",
        "Do you have a required certification?",
        "Do you have a related degree?",
        "Do you have experience with C++?",
        "Do you have management experience?",
        "How many years of industry specific experience do you have?",
        "Do you speak the required language?",
        "Location",
        "Title",
        "What salary do you expect for this position?",
        "In-person attendance is required 3 days a week. Is that fine?",
        "What did you like about the application?",
        "Cover letter",
        "Coverletter",
        "Personal statement",
        "What makes you a great fit?",
        "Are you eligible for rehire?",
        "Were you recommended by somebody?",
        "Where did you see the advert?",
        "Were you referred by an employee?",
        "Who referred you?",
        "Do you have a referral?",
        "Are you a current or former employee?",
        "Are you an internal candidate?",
        "Have you ever been employed by Acme?",
        "Have you ever worked for Acme?",
        "Have you interviewed with Acme in the last 6 months?",
        "How did you hear about Acme?",
        "What interests you most?",
        "Do you know anyone at Acme?",
        "Are you a customer?",
        "Have you used the product?",
        "What do you like about the product?",
        "Do you have experience with the product?",
        "Have you previously been with the bank?",
        "Is anyone in your family working in the firm?",
        "Do you hold shares in the firm?",
        "Have you been considered before?",
        "Have you ever been on the payroll?",
        "What was your salary at the firm?",
        "What pay did they offer?",
        "Did you get a bonus before?",
        "Gender of your manager",
        "Has a former boss convicted you?",
        "Anything to add?",
        "Notes",
        "Summary",
        "Source",
        "Headline",
    ],
)
def test_a_question_about_one_job_or_employer_is_not(label: str) -> None:
    assert question_key(asked(label), AMERICAN) is None


@pytest.mark.parametrize("section", ["compliance", "demographic"])
@pytest.mark.parametrize(
    "label",
    [
        "Are you an internal candidate?",
        "Do you have a conflict of interest?",
        "Do you own stock in the entity?",
        "Do you agree to the terms?",
    ],
)
def test_no_section_of_a_form_makes_every_question_one_about_the_person(
    label: str, section: SectionKind
) -> None:
    question = asked(label).model_copy(update={"section": section})

    assert question_key(question, AMERICAN) is None


def test_the_company_counts_only_where_it_is_the_one_that_asks() -> None:
    question = asked("Do you have experience with Kubernetes?")

    assert question_key(question, JobAsked("Kubernetes, Inc.", "us")) is None
    assert question_key(question, INDIAN) is not None


def test_a_choice_can_be_about_one_employer_too() -> None:
    question = choosing("Current title", "Former employee", "None of these")

    assert question_key(question, AMERICAN) is None


@pytest.mark.parametrize(
    "company",
    ["Docker, Inc.", "Docker Ltd", "Docker Pvt. Ltd.", "Docker (P) Ltd.", "Docker, L.L.C."],
)
def test_a_company_is_known_without_its_legal_form(company: str) -> None:
    question = asked("Do you have experience with Docker?")

    assert question_key(question, JobAsked(company, "us")) is None
    assert question_key(question, AMERICAN) is not None


@pytest.mark.parametrize(
    ("company", "answer"),
    [
        ("Meadow, Inc.", "Robin, and Meadow is dear to me"),
        ("The Meadow Garden Company", "Working at Meadow's garden"),
    ],
)
def test_an_answer_that_names_the_employer_is_not_kept(company: str, answer: str) -> None:
    question = asked("Current title")

    assert answer_to_keep(question, TextAnswer(text=answer), JobAsked(company, "us")) is None
    assert answer_to_keep(question, TextAnswer(text=answer), AMERICAN) is not None


def test_a_choice_that_names_the_employer_is_not_kept() -> None:
    question = choosing("Current employer", "Meadow", "Orchard")
    chosen = ChoiceAnswer(choice_ids=("2-Meadow",))

    assert answer_to_keep(question, chosen, JobAsked("Meadow, Inc.", "us")) is None


def test_a_long_text_is_written_for_one_employer() -> None:
    assert question_key(asked("Tell the story of your best garden", "long_text"), AMERICAN) is None


def test_what_was_kept_for_a_cover_letter_before_is_not_filled_in() -> None:
    letter = asked("Cover letter")
    given = GivenAnswer(
        question_key=hashlib.sha256(b"written\n\ncover letter").hexdigest(),
        label="Cover letter",
        value=GivenText(text="Dear Meadow team"),
    )

    assert recalled(letter, given, INDIAN) == ForThePerson(question_id="question_1")


@pytest.mark.parametrize("label", ["Do you need a visa?", "What salary do you expect?"])
def test_permission_and_pay_count_only_in_the_same_country(label: str) -> None:
    question = asked(label)

    assert question_key(question, AMERICAN) != question_key(question, INDIAN)
    assert question_key(question, SOMEWHERE) is None


def test_other_answers_count_in_every_country() -> None:
    assert question_key(asked("Gender"), SOMEWHERE) == question_key(asked("Gender"), INDIAN)


def test_a_different_explanation_makes_it_a_different_question() -> None:
    question = asked("Gender").model_copy(update={"section": "demographic"})
    explained = question.model_copy(update={"description": "As in your passport"})

    assert question_key(explained, AMERICAN)
    assert question_key(question, AMERICAN) != question_key(explained, AMERICAN)
    narrowed = asked("Degree").model_copy(update={"description": "Only those paid by an employer"})
    assert question_key(narrowed, AMERICAN) is None


@pytest.mark.parametrize("kind", ["file", "consent", "education_history", "hidden"])
def test_what_is_no_plain_answer_is_not_kept(kind: AnswerKind) -> None:
    assert question_key(asked("Certificate", kind), AMERICAN) is None


def test_a_written_answer_comes_back() -> None:
    given = kept(asked("Pronouns"), TextAnswer(text="they/them"))
    again = asked("Pronouns:", field="question_7")

    assert given.value == GivenText(text="they/them")
    assert recalled(again, given, INDIAN) == Answered(
        question_id="question_7", value=TextAnswer(text="they/them"), origin="given_before"
    )


def test_a_choice_comes_back_by_its_words() -> None:
    first = choosing("Gender", "Woman", "Man", "Prefer not to say")
    given = kept(first, ChoiceAnswer(choice_ids=("3-Prefer not to say",)))
    second = choosing("Gender", "Prefer not to say.", "Male")

    assert given.value == GivenChoices(labels=("Prefer not to say",))
    assert recalled(second, given) == Answered(
        question_id="question_9",
        value=ChoiceAnswer(choice_ids=("2-Prefer not to say.",)),
        origin="given_before",
    )


@pytest.mark.parametrize(
    "again",
    [
        choosing("Languages", "English", "French"),
        choosing("Languages", "English", "Hindi", "hindi", kind="multiple_choice"),
        choosing("Languages", "English", "Hindi"),
    ],
    ids=["one is missing", "one is there twice", "only one can be taken"],
)
def test_choices_come_back_only_when_all_fit(again: Question) -> None:
    first = choosing("Languages", "English", "Hindi", kind="multiple_choice")
    given = kept(first, ChoiceAnswer(choice_ids=("2-English", "2-Hindi")))

    assert recalled(first, given) != ForThePerson(question_id="question_9")
    assert recalled(again, given) == ForThePerson(question_id="question_9")


def test_a_written_answer_is_no_choice() -> None:
    given = kept(asked("Gender"), TextAnswer(text="Woman"))

    assert recalled(choosing("Gender", "Woman", "Man"), given) == ForThePerson(
        question_id="question_9"
    )


def test_a_choice_with_words_of_its_own_and_a_ticked_box_are_not_kept() -> None:
    question = choosing("Gender", "Woman", "Other")

    with_words = ChoiceAnswer(choice_ids=("2-Other",), free_text="Another")
    assert answer_to_keep(question, with_words, AMERICAN) is None
    assert answer_to_keep(asked("Agreed", "consent"), AgreedAnswer(), AMERICAN) is None


def test_only_what_is_open_is_recalled() -> None:
    question = asked("Pronouns")
    given = kept(question, TextAnswer(text="they/them"))
    known = Answered(question_id="question_1", value=TextAnswer(text="she/her"), origin="profile")

    for settled in (known, LeftEmpty(question_id="question_1")):
        assert recall_given(form(question), [settled], [given], AMERICAN) == (settled,)
    [opened] = recall_given(
        form(question), [ForTheModel(question_id="question_1")], [given], AMERICAN
    )
    assert isinstance(opened, Answered)


@pytest.mark.parametrize(("text", "fits"), [("4", True), ("4.5", True), ("about 4", False)])
def test_only_a_number_comes_back_for_a_number(text: str, *, fits: bool) -> None:
    years = asked("Years of experience")
    given = kept(years, TextAnswer(text=text))

    outcome = recalled(years.model_copy(update={"kind": "number"}), given)

    assert isinstance(outcome, Answered) is fits


def test_a_day_is_asked_each_time() -> None:
    assert question_key(asked("Your birthday", "date"), AMERICAN) is None
