import hashlib
from datetime import date, timedelta

import pycountry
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
from applywell.schemas.career import Certification, Education, Job, Language, Link, Skill
from applywell.schemas.profile import (
    ConfirmedFact,
    FactValue,
    FullName,
    Residence,
    WorkEligibility,
)
from applywell.schemas.resume_facts import PartialDate
from applywell.services.application_answers import (
    JobAsked,
    answer_to_keep,
    question_key,
    recall_given,
    still_counts,
)
from applywell.services.application_answers.given_before import last_day_in_its_application
from tests.services.application_answers.asking import asked, fact, form

AMERICAN = JobAsked("Example Orchard", "us")
INDIAN = JobAsked("Example Meadow", "india")
SOMEWHERE = JobAsked("Example Orchard", None)
TODAY = date(2026, 3, 15)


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


def to_keep(
    question: Question,
    answer: PersonAnswer,
    job: JobAsked = AMERICAN,
    facts: tuple[ConfirmedFact, ...] = (),
) -> GivenAnswer | None:
    return answer_to_keep(question, answer, job, facts, today=TODAY)


def kept(question: Question, answer: PersonAnswer, job: JobAsked = AMERICAN) -> GivenAnswer:
    given = to_keep(question, answer, job)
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
        "Age",
        "Region",
        "What is your home country?",
        "Home city",
        "Can you work remotely?",
        "Are you willing to travel up to 25% of the time?",
        "Are you willing to work weekends?",
        "Do you have a Security+ certification?",
        "Do you have experience with C\u266f?",
        "Do you have experience with C\uff0b\uff0b?",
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

    assert to_keep(question, TextAnswer(text=answer), JobAsked(company, "us")) is None
    assert to_keep(question, TextAnswer(text=answer), AMERICAN) is not None


def test_a_choice_that_names_the_employer_is_not_kept() -> None:
    question = choosing("Current employer", "Meadow", "Orchard")
    chosen = ChoiceAnswer(choice_ids=("2-Meadow",))

    assert to_keep(question, chosen, JobAsked("Meadow, Inc.", "us")) is None


def test_a_long_text_is_written_for_one_employer() -> None:
    assert question_key(asked("Tell the story of your best garden", "long_text"), AMERICAN) is None


def test_what_was_kept_for_a_cover_letter_before_is_not_filled_in() -> None:
    letter = asked("Cover letter")
    given = GivenAnswer(
        question_key=hashlib.sha256(b"written\n\ncover letter").hexdigest(),
        label="Cover letter",
        value=GivenText(text="Dear Meadow team"),
        rests_on="nothing",
        about=None,
        facts_key="",
        counts_until=TODAY,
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
    assert to_keep(question, with_words, AMERICAN) is None
    assert to_keep(asked("Agreed", "consent"), AgreedAnswer(), AMERICAN) is None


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


@pytest.mark.parametrize("label", ["City", "Where are you located?", "Current location", "State"])
def test_a_place_on_a_list_is_asked_each_time(label: str) -> None:
    assert question_key(asked(label), AMERICAN) is not None
    assert question_key(choosing(label, "Portland", "Seattle"), AMERICAN) is None


AUSTIN, DALLAS = (
    Residence(city=city, region="Texas", country="US") for city in ("Austin", "Dallas")
)
NURSE = Job(
    title="Nurse", employer="Riverside", start=PartialDate(year=2016, month=4), current=True
)
MATRON = NURSE.model_copy(update={"title": "Matron"})
BIOLOGY = Education(
    institution="University of Texas, Austin",
    degree="BSc",
    field="Biology",
    end=PartialDate(year=2019, month=5),
)


@pytest.mark.parametrize(
    ("label", "before", "after"),
    [
        ("City", AUSTIN, DALLAS),
        ("Legal name", FullName(name="Robin Sample"), FullName(name="Robin Example")),
        ("Current job title", NURSE, MATRON),
        ("What are your salary expectations?", NURSE, MATRON),
        ("How many years of experience do you have?", NURSE, MATRON),
        ("Do you have experience with Python?", Skill(name="Go"), Skill(name="Python")),
        ("Highest level of education", Education(degree="BSc"), Education(degree="MSc")),
        ("Do you have a Master's degree?", Education(degree="BSc"), Education(degree="MSc")),
        ("Do you speak German?", Language(name="English"), Language(name="German")),
        ("Do you have a PMP certification?", Certification(name="CPR"), Certification(name="PMP")),
        (
            "LinkedIn profile URL",
            Link(link_kind="linkedin", url="https://linkedin.com/in/robin"),
            Link(link_kind="linkedin", url="https://linkedin.com/in/robin-sample"),
        ),
        (
            "Will you require visa sponsorship?",
            WorkEligibility.for_market("us", authorized=True, needs_sponsorship=True),
            WorkEligibility.for_market("us", authorized=True, needs_sponsorship=False),
        ),
    ],
)
def test_an_answer_counts_until_the_profile_says_something_else(
    label: str, before: FactValue, after: FactValue
) -> None:
    given = to_keep(asked(label), TextAnswer(text="Yes"), AMERICAN, (fact(before),))

    assert given is not None
    assert still_counts(given, (fact(before),), today=TODAY)
    assert not still_counts(given, (fact(after),), today=TODAY)


def test_what_the_profile_does_not_hold_counts_whatever_it_says() -> None:
    given = to_keep(asked("Pronouns"), TextAnswer(text="they/them"), AMERICAN, (fact(AUSTIN),))

    assert given is not None
    assert still_counts(given, (fact(DALLAS), fact(NURSE)), today=date(2027, 3, 15))
    assert not still_counts(given, (fact(AUSTIN),), today=date(2027, 3, 16))


@pytest.mark.parametrize(
    ("today", "expected"),
    [(date(2026, 4, 30), True), (date(2026, 5, 1), False), (date(2027, 1, 1), False)],
)
def test_experience_is_asked_again_as_it_grows(today: date, *, expected: bool) -> None:
    facts = (fact(NURSE.model_copy(update={"start": PartialDate(year=2016, month=5)})),)
    question = asked("How many years of experience do you have?")
    given = to_keep(question, TextAnswer(text="9"), AMERICAN, facts)

    assert given is not None
    assert still_counts(given, facts, today=today) is expected


PORTFOLIO = Link(link_kind="github", url="https://github.com/robin-sample")
EARLIER = Job(
    title="Carer",
    employer="Hillside",
    start=PartialDate(year=2012, month=1),
    end=PartialDate(year=2014, month=1),
)


@pytest.mark.parametrize(
    ("label", "before", "added"),
    [
        ("Current job title", NURSE, EARLIER),
        ("Expected salary", NURSE, EARLIER),
        ("Do you have experience with Python?", NURSE, Skill(name="Excel")),
        ("How many years of experience do you have?", NURSE, Skill(name="Excel")),
        ("Do you speak German?", Language(name="German"), Language(name="French")),
        ("Do you have a PMP certification?", Certification(name="PMP"), Certification(name="CPR")),
        ("Twitter", NURSE, PORTFOLIO),
        (
            "Citizenship status",
            NURSE,
            WorkEligibility.for_market("india", authorized=True, needs_sponsorship=False),
        ),
    ],
)
def test_an_answer_goes_on_counting_when_something_else_is_added(
    label: str, before: FactValue, added: FactValue
) -> None:
    given = to_keep(asked(label), TextAnswer(text="Yes"), AMERICAN, (fact(before),))

    assert given is not None
    assert still_counts(given, (fact(before), fact(added)), today=TODAY)


def test_other_words_about_a_job_change_no_answer_about_it() -> None:
    reworded = NURSE.model_copy(update={"highlights": ("Ran a ward",), "location": "Austin"})
    for label in ("Current employer", "Notice period", "Years of experience"):
        given = to_keep(asked(label), TextAnswer(text="Yes"), AMERICAN, (fact(NURSE),))

        assert given is not None
        assert still_counts(given, (fact(reworded),), today=TODAY)


@pytest.mark.parametrize(
    ("label", "answer"),
    [
        ("Do you have a valid CPR certification?", "Yes"),
        ("Do you have a valid driving licence?", "Yes"),
        ("Do you need a visa?", "Yes"),
        ("Expected salary", "60,000"),
        ("Do you speak German?", "Yes"),
        ("Are you at least 18 years of age?", "Yes"),
    ],
)
def test_what_can_change_by_itself_is_asked_again_after_a_while(label: str, answer: str) -> None:
    given = kept(asked(label), TextAnswer(text=answer))

    assert still_counts(given, (), today=date(2026, 6, 13))
    assert not still_counts(given, (), today=date(2026, 6, 14))


@pytest.mark.parametrize(
    ("end", "last_day"),
    [
        (PartialDate(year=2026, month=5), date(2026, 4, 30)),
        (PartialDate(year=2026, month=3), date(2026, 3, 31)),
        (PartialDate(year=2026, month=None), date(2026, 4, 14)),
        (PartialDate(year=2025, month=None), date(2026, 6, 13)),
        (PartialDate(year=2027, month=5), date(2026, 6, 13)),
        (None, date(2026, 6, 13)),
    ],
)
def test_a_degree_is_asked_about_again_when_the_course_ends(
    end: PartialDate | None, last_day: date
) -> None:
    course = fact(Education(degree="BSc", end=end))
    question = asked("Do you have a bachelor's degree?")
    given = to_keep(question, TextAnswer(text="No"), AMERICAN, (course,))

    assert given is not None
    assert given.counts_until == last_day


@pytest.mark.parametrize(
    ("label", "answer"),
    [
        ("Notice period", "Free from 1 April"),
        ("Notice period", "Available next month"),
        ("Citizenship status", "F-1 OPT until 2026"),
        ("Notice period", "in 3 weeks"),
        ("Notice period", "from Monday"),
        ("Notice period", "My last day is the 15th"),
        ("Notice period", "Until the end of this month"),
        ("Notice period", "10 days left"),
        ("Notice period", "01.04."),
        ("Citizenship status", "OPT, expires in 2 months"),
        ("Do you have a PMP certification?", "I sit the exam soon"),
        ("Do you have a valid driving licence?", "Until 03/2027"),
        ("Are you at least 18 years of age?", "No"),
        ("Notice period", "15.4"),
        ("Notice period", "In a couple of weeks"),
        ("Notice period", "In ten days"),
        ("Notice period", "After my project is over"),
        ("Notice period", "Available May"),
        ("Notice period", "Serving my notice"),
        ("Notice period", "By the 15th"),
        ("Do you need a visa?", "H-1B renewal pending"),
        ("Do you have a CPA license?", "Exam scheduled"),
        ("Current location", "Moving to Dallas next week"),
        ("Current location", "Austin until 1 April, then Dallas"),
        ("Current location", "Dallas from 1 April"),
        ("Graduation date", "Next month"),
        ("Current employer", "None, starting at Riverside on 1 April"),
        ("Notice period", "Currently in notice period"),
        ("Notice period", "15 days notice remaining"),
        ("Notice period", "Already resigned"),
        ("Notice period", "Notice period running, 20 days"),
        ("Notice period", "20 more days"),
        ("Notice period", "EOM"),
        ("Visa status", "H-1B transfer filed"),
        ("Do you have a CPA license?", "Planning to take it"),
        ("Do you have a CPA license?", "Currently pursuing"),
        ("Degree", "Final year of BSc"),
        ("Degree", "BSc, graduating in June"),
        ("Current location", "Dallas in May"),
    ],
)
def test_an_answer_that_time_overtakes_is_not_kept(label: str, answer: str) -> None:
    assert to_keep(asked(label), TextAnswer(text=answer)) is None


@pytest.mark.parametrize(
    ("label", "answer"),
    [
        ("Notice period", "4 weeks"),
        ("Notice period", "90 days"),
        ("Notice period", "One month"),
        ("Notice period", "Immediately"),
        ("How many years of Python experience do you have?", "1.5 years"),
        ("Expected salary", "2000 USD"),
        ("Expected salary", "1900/month"),
        ("Are you at least 18 years of age?", "Yes, I am"),
        ("Citizenship status", "US citizen"),
        ("Citizenship status", "Permanent resident"),
        ("Citizenship status", "Green card holder"),
        ("Citizenship status", "US citizen since 2015"),
        ("Nationality", "Indian"),
        ("Visa status", "H-1B"),
        ("Marital status", "Single"),
        ("Notice period", "1 month notice"),
        ("Notice period", "2-4 weeks"),
        ("Notice period", "From 2 to 4 weeks"),
        ("Notice period", "2 weeks after the offer"),
        ("Notice period", "Available immediately"),
        ("Notice period", "Available now"),
        ("Notice period", "N/A"),
        ("How many years of Python experience do you have?", "5+"),
        ("How many years of Python experience do you have?", "5+ years"),
        ("How many years of Python experience do you have?", "3-5 years"),
        ("How many years of Python experience do you have?", "10.5"),
        ("How many years of Python experience do you have?", "3.2 years"),
        ("How many years of Python experience do you have?", "seven"),
        ("Do you have experience with Python?", "Yes."),
        ("Do you have experience with Python?", "Yes, 5 years"),
        ("Do you have a valid driving licence?", "Yes, class B"),
        ("Do you have a valid driving licence?", "Yes, from another state"),
        ("Do you need a visa?", "Yes, I may need one later"),
        ("Last name", "Till"),
        ("Notice period", "2 weeks after resignation"),
        ("Notice period", "1 month after giving notice"),
        ("Notice period", "Two weeks once I accept"),
        ("Do you have experience with Python?", "Yes, Python 3.11"),
        ("Do you have experience with Python?", "Yes, 8/10"),
        ("Do you have experience with Python?", "Yes, 2000 hours"),
        ("How many years of Python experience do you have?", "2.75"),
        ("Do you have a valid driving licence?", "Yes, 1st class"),
        ("Expected salary", "Starting at 60000"),
        ("Nationality", "British"),
        ("Nationality", "Nigerian"),
        ("Nationality", "Mexican"),
        ("Nationality", "Filipino"),
        ("Nationality", "Pakistani"),
        ("Nationality", "South Korean"),
        ("Nationality", "New Zealander"),
        ("Nationality", "Citizen of Nigeria"),
        ("Citizenship status", "Lawful Permanent Resident"),
        ("Notice period", "ASAP"),
        ("Notice period", "As soon as possible"),
        ("Notice period", "30 calendar days"),
        ("Notice period", "I can start immediately"),
        ("Notice period", "My notice period is 30 days"),
        ("Notice period", "30 days, negotiable"),
        ("Notice period", "None"),
        ("Notice period", "As per company policy"),
        ("Notice period", "30"),
        ("Do you have a CPA license?", "Yes, active license"),
        ("Do you have a CPA license?", "Yes, CPA"),
        ("Expected salary", "$60,000"),
        ("Expected salary", "60,000 - 80,000 USD"),
        ("Expected salary", "12,00,000 INR"),
        ("Which languages do you speak?", "English (native), Hindi and Spanish"),
        ("Do you speak German?", "Yes, B2 level"),
        ("Marital status", "Married"),
        ("Current location", "Austin, TX"),
        ("Current location", "Austin, TX 78701"),
        ("Current location", "Bengaluru, Karnataka, India"),
        ("Current location", "Toronto, Ontario, Canada"),
        ("Current location", "London, UK"),
        ("Zip code", "78701"),
        ("Current location", "Washington, D.C."),
        ("Current location", "New York, NY, U.S.A."),
        ("Current location", "Quezon City, Metro Manila, Philippines"),
        ("Time zone", "EST"),
        ("Time zone", "Pacific Time (UTC-8)"),
        ("How many years of Python experience do you have?", "5yrs"),
        ("Do you have experience with Python?", "Basic"),
        ("Do you have experience with Python?", "Yes, currently using it"),
        ("Do you have a CPA license?", "Yes, Texas"),
        ("Do you have a valid driving licence?", "Yes, CDL"),
        ("Do you have a valid driving licence?", "Yes, full UK licence"),
        ("Highest level of education", "Bachelor's degree (BA, BS)"),
        ("Degree", "BSc (Hons)"),
        ("GPA", "3.8 out of 4.0"),
        ("Expected salary", "60k"),
        ("Expected salary", "12 LPA"),
        ("Do you need a visa?", "Yes, now or at any time in the future"),
        ("Notice period", "Longer than 3 months"),
        ("Expected salary", "$30 an hour"),
        ("Expected salary", "60000 a year"),
        ("Expected salary", "75,000 CAD"),
        ("Expected salary", "As per market"),
        ("Expected salary", "Flexible"),
        ("Expected salary", "Over $100,000"),
        ("Expected salary", "Less than 50,000"),
        ("Expected salary", "More than 100,000"),
        ("Expected salary", "100,000 or more"),
        ("Highest level of education", "High school diploma or equivalent"),
        ("Highest level of education", "Some college"),
        ("Highest level of education", "Less than high school"),
        ("Highest level of education", "Graduate degree"),
        ("Highest level of education", "Bachelor's degree in business administration"),
        ("Highest level of education", "BA in law from university"),
        ("Postal code", "SW1A 1AA"),
        ("Postal code", "M5V 3L9"),
        ("Current location", "Austin TX"),
        ("Current location", "Austin Texas USA"),
        ("Current location", "Queens, NY"),
        ("Current location", "123 Main St, Austin, TX 78701"),
        ("Current location", "12 Oak Road, Apt 4B, Austin, TX"),
        ("Current location", "The Netherlands"),
        ("Current location", "Türkiye"),
        ("Current location", "Montréal, Québec, Canada"),
        ("Time zone", "AEST"),
        ("Time zone", "Central European Time"),
        ("Do you have a CPA license?", "Yes, New York"),
        ("Do you need a visa?", "Yes, now"),
        ("Current location", "The Hague"),
        ("Current location", "The Bronx, NY"),
        ("Current location", "Staten Island, NY"),
        ("Current location", "500 Broadway, New York, NY"),
        ("Current location", "77 Park Place, New York"),
        ("Current location", "1 Oak Way, Austin, TX"),
        ("Current location", "12 Oak Close, London"),
        ("Current location", "123 Main St #4, Austin, TX"),
        ("Current location", "PO Box 12, Austin, TX"),
        ("Current location", "Portland OR"),
        ("Current location", "Portland, or"),
        ("Current location", "Unit B, 12 Oak Road, Austin"),
        ("Postal code", "D02 X285"),
        ("Postal code", "D02 AF30"),
        ("Expected salary", "As per industry standards"),
        ("Expected salary", "Not less than 60000"),
        ("Expected salary", "1.2 million"),
        ("Expected salary", "$1.2M"),
        ("Expected salary", "No less than 60000"),
        ("Expected salary", "$1,200 biweekly"),
        ("Expected salary", "60000 before tax"),
        ("Do you need a visa?", "Yes, H1B now"),
        ("Highest level of education", "Professional degree"),
        ("Degree", "Doctor of Medicine"),
        ("GPA", "3.8 of 4"),
        ("GPA", "3 of 4"),
        ("Degree", "BSc, GPA 3.8/4"),
        ("Current location", "portland or"),
        ("Current location", "PORTLAND OR"),
        ("Current location", "Portland OR 97201"),
        ("Current location", "Portland OR USA"),
        ("Current location", "Portland OR United States"),
        ("Current location", "Toronto ON Canada"),
        ("Current location", "Toronto, ON Canada"),
        ("Current location", "Portland, OR USA"),
        ("Current location", "Toronto ON M5V 2T6"),
        ("Current location", "Toronto ON M5V 2T6 Canada"),
        ("Current location", "portland or 97201"),
        ("Current location", "Portland OR 97201-1234, USA"),
        ("Current location", "Portland OR 97201 USA"),
        ("Current location", "Jammu & Kashmir, India"),
        ("Current location", "Port of Spain, Trinidad & Tobago"),
        ("Current location", "Newfoundland & Labrador, Canada"),
        ("Current location", "Brighton & Hove, UK"),
        ("Degree", "BTech completed with 75%"),
        ("Degree", "BTech completed (75%)"),
        ("Current location", "Sector 62, Noida"),
        ("Current location", "4th Floor, 1 Main Street, Austin"),
        ("Degree", "LLB"),
        ("Degree", "BEng"),
        ("Degree", "Bachelor of Laws"),
        ("Degree", "BSc, GPA 3 of 4"),
        ("Degree", "BSc 75%"),
        ("Expected salary", "60000 plus bonus"),
        ("Expected salary", "DOE"),
        ("Expected salary", "Depends on experience"),
    ],
)
def test_an_answer_that_stays_true_is_kept(label: str, answer: str) -> None:
    given = kept(asked(label), TextAnswer(text=answer))

    assert given.counts_until >= TODAY + timedelta(days=90)


@pytest.mark.parametrize(
    ("label", "answer"),
    [
        ("Notice period", "Contract still has some weeks"),
        ("Visa status", "OPT"),
        ("Do you have a CPA license?", "Two of four parts"),
        ("Current location", "Austin for 3 months"),
        ("Current location", "Temporarily in Austin"),
        ("Current location", "Travelling"),
        ("Notice period", "Under notice period"),
        ("Notice period", "I am under notice"),
        ("Notice period", "Within my notice period"),
        ("Notice period", "2 more weeks"),
        ("Notice period", "1 more month"),
        ("Notice period", "20 days more"),
        ("Notice period", "10 days to serve"),
        ("Notice period", "Notice over"),
        ("Notice period", "My notice is over"),
        ("Notice period", "Available from the first"),
        ("Notice period", "05 01"),
        ("Notice period", "5-1"),
        ("Current job title", "Nurse, on maternity leave"),
        ("Current job title", "Nurse on maternity leave"),
        ("Current job title", "Intern, ends June"),
        ("Current job title", "Nurse - 30 June"),
        ("Current employer", "Riverside (leaving)"),
        ("Current employer", "Unemployed"),
        ("Current employer", "None"),
        ("Do you have a valid driving licence?", "Suspended"),
        ("Do you have a valid driving licence?", "Learner's permit"),
        ("Degree", "BSc (expected 2027)"),
        ("Degree", "Currently studying"),
        ("Degree", "Awaiting results"),
        ("Degree", "PhD candidate"),
        ("Do you have experience with Python?", "Learning it"),
        ("Do you have experience with Python?", "Taking a course"),
        ("Do you speak German?", "Learning German"),
        ("Current location", "Austin, relocation planned"),
        ("Current location", "Moving Dallas"),
        ("Current location", "Austin (short stay)"),
        ("Current location", "Austin, sublet ends June"),
        ("Current location", "Austin on vacation"),
        ("Current location", "Airbnb Austin"),
        ("Current location", "Hotel"),
        ("Current location", "On the road"),
        ("Current location", "With friends, Austin"),
        ("Current location", "Dallas next"),
        ("Current job title", "Career break"),
        ("Current job title", "Accountant"),
        ("Current job title", "End of Year Accountant"),
        ("Current job title", "Nurse on bench"),
        ("Current job title", "Nurse for 3 months"),
        ("Current job title", "Nurse, resigned"),
        ("Current employer", "Between employers"),
        ("Current employer", "Just left Riverside"),
        ("Current employer", "Riverside contract finished"),
        ("Current employer", "Tomorrow.io"),
        ("Highest level of education", "High school senior"),
        ("Highest level of education", "In my last year"),
        ("Highest level of education", "In high school"),
        ("Highest level of education", "Almost BSc"),
        ("Highest level of education", "Doing BSc"),
        ("Degree", "BSc 2027"),
        ("Degree", "BSc last semester"),
        ("Degree", "Final exams"),
        ("Visa status", "B2 now"),
        ("Degree", "BA, in law school"),
        ("Degree", "Bachelor's, in business school"),
        ("Degree", "MBA since 2025"),
        ("Degree", "BSc since 2024"),
        ("Degree", "BSc 3 of 4"),
        ("Degree", "BSc, in MBA"),
        ("Degree", "BSc, in a master's"),
        ("Degree", "BA, in college"),
        ("Degree", "Undergraduate"),
        ("Do you have experience with Python?", "Not currently"),
        ("Do you have experience with Python?", "No, not currently"),
        ("Do you have experience with Python?", "Currently not"),
        ("Do you have a CPA license?", "No, not current"),
        ("Current location", "2 days on the road"),
        ("Current location", "3 weeks at Oak Road"),
        ("Current location", "To Austin"),
        ("Current location", "Austin TX for now"),
        ("Current job title", "Over"),
        ("Current employer", "Less than before"),
        ("Current location", "Flat share, London"),
        ("Current location", "Apartment hunting, Austin"),
        ("Current location", "Apartment sublet, Austin"),
        ("Current location", "Suite hotel, Dallas"),
        ("Current location", "Unit temporary, Austin"),
        ("Current location", "2 nights Airbnb Main Street, Austin"),
        ("Current location", "5 nights hotel Oak Road"),
        ("Current location", "30 minutes drive, Austin"),
        ("Current location", "5 miles from Main Street"),
        ("Current location", "India to Canada"),
        ("Current location", "London to Germany"),
        ("Current location", "Texas to California"),
        ("Current location", "TEXAS TO CALIFORNIA"),
        ("Current location", "Dallas or Oklahoma"),
        ("Current location", "Austin OR CA"),
        ("Degree", "BSc 3 out of 4"),
        ("Degree", "BSc 3/4"),
        ("Current location", "India to US"),
        ("Current location", "India TO US"),
        ("Current location", "INDIA TO US"),
        ("Current location", "Dallas to USA"),
        ("Current location", "Austin or US"),
        ("Current location", "Austin on Canada"),
        ("Current location", "Austin, or US"),
        ("Current location", "Toronto TO Canada"),
        ("Current location", "AUSTIN OR US"),
        ("Current location", "Canada OR US"),
        ("Current location", "Dallas in 2027"),
        ("Current location", "Austin & Dallas"),
        ("Current location", "India -> Canada"),
        ("Current location", "London > Germany"),
        ("Current location", "India & Canada"),
        ("Current location", "Texas OR California"),
        ("Current location", "Austin TO Canada"),
        ("Current location", "2 mo sublet Main St, Austin"),
        ("Current location", "1 temp housing Oak Road, Austin"),
        ("Degree", "BSc 75% completed"),
        ("Degree", "GPA 3.5, BSc 3/4"),
        ("Degree", "MBA 50% completed"),
        ("Degree", "BSc, completed 50%"),
        ("Degree", "MBA completed 50%"),
        ("Degree", "BSc (completed 75%)"),
        ("Degree", "BSc, have completed 50% of degree"),
        ("Degree", "BSc 3 completed out of 4"),
        ("Degree", "BSc 3-4"),
        ("Degree", "BSc, 12 of 16"),
        ("Degree", "High school 11 of 12"),
        ("Degree", "MBA in 2"),
        ("Degree", "BA, in law degree"),
        ("Degree", "BA, in my law degree"),
        ("Degree", "BA, in business administration degree"),
        ("Degree", "BA, in vocational education"),
        ("Expected salary", "60000 after a raise"),
    ],
)
def test_an_answer_in_words_that_may_pass_counts_for_a_month(label: str, answer: str) -> None:
    given = kept(asked(label), TextAnswer(text=answer))

    assert given.counts_until == TODAY + timedelta(days=30)


@pytest.mark.parametrize("word", ["or", "OR", "in", "IN", "to", "TO", "on", "ON"])
def test_a_joining_word_before_any_state_is_no_code_of_a_state(word: str) -> None:
    states = [one.name for one in pycountry.subdivisions if one.country_code in ("US", "CA", "IN")]
    kept_long = [
        state
        for state in states
        if kept(asked("Current location"), TextAnswer(text=f"Dallas {word} {state}")).counts_until
        > TODAY + timedelta(days=30)
    ]

    assert len(states) > 100
    assert kept_long == []


@pytest.mark.parametrize("code", ["OR", "IN", "ME"])
@pytest.mark.parametrize("country", ["US", "USA", "United States", "United States of America"])
def test_a_code_of_a_state_before_its_country_is_no_joining_word(code: str, country: str) -> None:
    given = kept(asked("Current location"), TextAnswer(text=f"Portland {code} {country}"))

    assert given.counts_until == TODAY + timedelta(days=365)


@pytest.mark.parametrize(
    ("label", "answer", "held"),
    [
        ("Current job title", "Nurse", NURSE),
        ("Current job title", "nurse at Riverside", NURSE),
        ("Current employer", "Riverside, Inc.", NURSE),
        ("Current employer", "Acme", NURSE.model_copy(update={"employer": "Acme, Inc."})),
        (
            "Current job title",
            "Assistant Manager - Sales",
            NURSE.model_copy(update={"title": "Assistant Manager - Sales"}),
        ),
        (
            "Current job title",
            "End of Year Accountant",
            NURSE.model_copy(update={"title": "End of Year Accountant"}),
        ),
        (
            "Current location",
            "Winston-Salem, NC",
            Residence(city="Winston-Salem", region="NC", country="US"),
        ),
        ("Degree", "BSc, Biology", BIOLOGY),
        ("Degree", "BSc Biology 2019", BIOLOGY),
        ("Degree", "BSc, 05/2019", BIOLOGY),
        ("School", "University of Texas, Austin", BIOLOGY),
        ("Graduation date", "May 2019", BIOLOGY),
        (
            "Do you have experience with Python?",
            "Yes, at Riverside",
            NURSE.model_copy(update={"start": None}),
        ),
    ],
)
def test_what_the_profile_names_stays_true(label: str, answer: str, held: FactValue) -> None:
    said, question = TextAnswer(text=answer), asked(label)

    known = to_keep(question, said, AMERICAN, (fact(held),))
    unknown = to_keep(question, said)

    assert known is not None
    assert unknown is not None
    assert known.counts_until >= TODAY + timedelta(days=90)
    assert unknown.counts_until == TODAY + timedelta(days=30)


@pytest.mark.parametrize(
    ("label", "name"),
    [
        ("Current employer", "Coming Soon Ltd"),
        ("Current employer", "This Week in Tech"),
        ("Current employer", "Soon's Bakery"),
        ("Current job title", "Going to Market Lead"),
        ("Current job title", "In Progress Reporter"),
        ("Current job title", "Expiry Checker"),
    ],
)
def test_a_name_in_the_profile_is_no_time(label: str, name: str) -> None:
    part = "employer" if label == "Current employer" else "title"
    profile = (fact(NURSE.model_copy(update={part: name})),)

    known = to_keep(asked(label), TextAnswer(text=name), AMERICAN, profile)

    assert known is not None
    assert known.counts_until == TODAY + timedelta(days=90)
    assert to_keep(asked(label), TextAnswer(text=f"{name}, until June"), AMERICAN, profile) is None


def test_words_beside_a_choice_can_pass_too() -> None:
    question = choosing("Notice period", "None", "Other")
    chosen = ChoiceAnswer(choice_ids=("2-Other",), free_text="Free from 1 April")

    last_day = last_day_in_its_application(question, chosen, AMERICAN, (), TODAY)

    assert last_day == TODAY + timedelta(days=14)


@pytest.mark.parametrize(
    ("answer", "days", "expected"),
    [
        ("Serving notice period", 14, False),
        ("Contract still has some weeks", 31, False),
        ("Contract still has some weeks", 30, True),
        ("4 weeks", 90, True),
    ],
)
def test_what_was_kept_by_other_rules_counts_no_longer_than_now(
    answer: str, days: int, *, expected: bool
) -> None:
    question = asked("Notice period")
    given = kept(question, TextAnswer(text="4 weeks")).model_copy(
        update={
            "value": GivenText(text=answer),
            "counts_until": TODAY + timedelta(days=days),
        }
    )

    assert still_counts(given, (), today=TODAY) is expected


@pytest.mark.parametrize(
    ("label", "choice", "stays_true"),
    [
        ("Notice period", "Serving notice period", False),
        ("Notice period", "30 days from now", False),
        ("Notice period", "Available soon", False),
        ("Notice period", "This week", False),
        ("Do you need a visa?", "Yes, my OPT is ending soon", False),
        ("Do you have a CPA license?", "Exam scheduled", False),
        ("Do you have a CPA license?", "In progress", False),
        ("Notice period", "30 days or less", True),
        ("Notice period", "Within 2 weeks", True),
        ("Notice period", "Between 1 and 3 months", True),
        ("Do you need a visa?", "Yes, I may need one later", True),
        ("Do you need a visa?", "Yes, now or in the future", True),
        ("Do you need a visa?", "No, not now or in the future", True),
        ("Notice period", "In notice period", False),
        ("Do you have experience with Python?", "0-1.5 years", True),
    ],
)
def test_a_choice_is_kept_unless_it_soon_passes(label: str, choice: str, stays_true: bool) -> None:
    question = choosing(label, choice, "No")
    chosen = ChoiceAnswer(choice_ids=(f"2-{choice}",))

    last_day = last_day_in_its_application(question, chosen, AMERICAN, (), TODAY)

    assert (to_keep(question, chosen) is not None) is stays_true
    assert last_day == TODAY + timedelta(days=90 if stays_true else 14)


@pytest.mark.parametrize(
    ("label", "answer", "days"),
    [
        ("When can you start?", "On 1 April", 14),
        ("Notice period", "Free from 1 April 2026", 14),
        ("Current job title", "Nurse, last day 30 June", 30),
        ("Citizenship status", "OPT, expires in 2 months", 14),
        ("Do you have a valid passport?", "Yes", 30),
        ("Notice period", "4 weeks", 90),
        ("City", "Austin", 365),
    ],
)
def test_every_answer_in_an_application_has_a_last_day(label: str, answer: str, days: int) -> None:
    said = TextAnswer(text=answer)

    last_day = last_day_in_its_application(asked(label), said, AMERICAN, (), TODAY)

    assert last_day == TODAY + timedelta(days=days)


def test_a_letter_is_not_asked_for_again_soon() -> None:
    letter = asked("Why this garden?", "long_text")

    last_day = last_day_in_its_application(
        letter, TextAnswer(text="Since May"), AMERICAN, (), TODAY
    )

    assert last_day == TODAY + timedelta(days=90)


@pytest.mark.parametrize(
    ("label", "added"),
    [
        ("Do you have experience with JavaScript?", Skill(name="JS")),
        ("Do you have experience with Kubernetes?", Skill(name="k8s")),
        ("Do you have experience with PostgreSQL?", Skill(name="Postgres")),
        ("Do you have experience with AWS?", Skill(name="Amazon Web Services")),
        ("Do you have experience with NodeJS?", Skill(name="Node.js")),
        ("Do you have experience with SQL?", Skill(name="MySQL")),
        ("Do you have a CPA license?", Certification(name="Certified Public Accountant")),
        ("Do you have a PMP certification?", Skill(name="Project Management Professional")),
        ("Do you have a RN license?", Certification(name="Registered Nurse")),
        ("Do you speak Mandarin?", Language(name="Chinese")),
        ("Do you speak Farsi?", Language(name="Persian")),
        ("Do you speak Punjabi?", Language(name="Panjabi")),
        ("Do you speak Spanish?", Language(name="Español")),
        ("Do you have a RN license?", Certification(name="Nursing")),
        ("Do you have a nursing license?", Certification(name="RN")),
        ("Do you have experience with software development?", Skill(name="Software Engineering")),
        ("Do you have experience with software development?", Skill(name="Python")),
        ("Do you have experience with Excel?", Skill(name="Microsoft Office")),
        ("Do you have experience with PowerPoint?", Skill(name="MS Office")),
        ("Do you have experience with cleaning?", Skill(name="Housekeeping")),
        ("Do you have experience with caregiving?", Skill(name="Home Care")),
        ("Do you have experience with shell scripting?", Skill(name="Bash")),
        ("Do you have experience with JavaScript?", Skill(name="React")),
        ("Do you have experience with Python?", Skill(name="Django")),
        ("Do you have experience with React Native?", Skill(name="Java")),
        ("Do you speak Akan?", Language(name="Twi")),
    ],
)
def test_another_name_for_what_was_asked_ends_the_answer(label: str, added: FactValue) -> None:
    given = to_keep(asked(label), TextAnswer(text="No"))

    assert given is not None
    assert not still_counts(given, (fact(added),), today=TODAY)


@pytest.mark.parametrize(
    ("answered", "last_day"),
    [
        (date(2026, 2, 20), date(2026, 3, 31)),
        (date(2026, 3, 20), date(2026, 3, 31)),
        (date(2026, 4, 5), date(2026, 4, 12)),
        (date(2026, 4, 28), date(2026, 4, 30)),
        (date(2026, 5, 1), date(2026, 7, 30)),
    ],
)
def test_the_month_in_which_a_year_is_completed_ends_an_answer_about_years(
    answered: date, last_day: date
) -> None:
    question = asked("Do you have at least 10 years of experience?")
    given = answer_to_keep(
        question, TextAnswer(text="No"), AMERICAN, (fact(NURSE),), today=answered
    )

    assert given is not None
    assert given.counts_until == last_day


def test_only_the_present_job_ends_an_answer_about_it() -> None:
    ended = EARLIER.model_copy(update={"end": PartialDate(year=2026, month=None)})
    given = to_keep(
        asked("Current employer"),
        TextAnswer(text="Riverside"),
        AMERICAN,
        (fact(NURSE), fact(ended)),
    )

    assert given is not None
    assert given.counts_until == TODAY + timedelta(days=90)


def test_a_time_zone_means_the_same_on_every_list() -> None:
    assert question_key(choosing("Time zone", "Central", "Eastern"), AMERICAN) is not None
