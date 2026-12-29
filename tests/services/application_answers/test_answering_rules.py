from datetime import date, timedelta

from applywell.db.applications import ANSWERING_RULES
from applywell.schemas.application_answers import Answered, ChoiceAnswer, TextAnswer
from applywell.schemas.career import Certification, Job, Language, Link, Skill
from applywell.schemas.profile import Phone, Residence, WorkEligibility
from applywell.schemas.resume_facts import PartialDate
from applywell.services.application_answers import JobAsked, answer_by_code
from applywell.services.application_answers.given_before import last_day_in_its_application
from tests.services.application_answers.asking import applicant, asked, fact, form

PERSON = applicant(
    fact(Residence(city="Austin", region="Texas", country="US")),
    fact(
        Job(
            title="Nurse", employer="Riverside", start=PartialDate(year=2016, month=4), current=True
        )
    ),
    fact(Skill(name="Excel")),
    fact(Language(name="Spanish")),
    fact(Certification(name="PMP")),
    fact(Link(link_kind="linkedin", url="https://linkedin.com/in/robin-sample")),
    fact(Phone(number="+12025550123")),
    fact(WorkEligibility.for_market("us", authorized=True, needs_sponsorship=False)),
)
RULES = "13"
ANSWERS = {
    "Are you authorized to work in the US?": "1",
    "Will you require sponsorship?": "0",
    "Do you live in the US?": "1",
    "Do you live in Austin?": None,
    "Do you live in the US or Canada?": None,
    "Are you a resident of the US?": None,
    "Are you currently employed?": None,
    "Do you have 5 years of experience?": None,
    "Do you know Excel?": None,
    "Do you speak Spanish?": None,
    "Do you have a PMP certification?": None,
    "Are you willing to relocate?": None,
    "Can you work remotely?": None,
}
TEXTS = {
    "City": "Austin",
    "State": "Texas",
    "Country": "United States",
    "Home country": None,
    "Current location": "Austin, Texas, United States",
    "Current employer": None,
    "Current job title": None,
    "Years of experience": None,
    "How did you hear about this job?": "Your careers page",
    "How did you hear about us?": None,
    "LinkedIn Profile, if available": "https://linkedin.com/in/robin-sample",
    "LinkedIn or website": None,
    "Mobile": "+12025550123",
}
DAYS = {
    ("City", "Austin"): 365,
    ("City", "Austin on vacation"): 30,
    ("City", "Apartment hunting, Austin"): 30,
    ("City", "Dallas or Oklahoma"): 30,
    ("City", "India -> Canada"): 30,
    ("City", "India to US"): 30,
    ("City", "Dallas OR Oklahoma"): 30,
    ("City", "Portland OR USA"): 365,
    ("City", "Toronto ON Canada"): 365,
    ("City", "Jammu & Kashmir, India"): 365,
    ("City", "The Hague"): 365,
    ("City", "123 Main St, Austin TX"): 365,
    ("Notice period", "4 weeks"): 90,
    ("Notice period", "2 more weeks"): 30,
    ("Notice period", "Until June"): 14,
    ("Current job title", "Nurse"): 90,
    ("Current job title", "Career break"): 30,
    ("Expected salary", "60,000 USD"): 90,
    ("Expected salary", "Over $100,000"): 90,
    ("Degree", "BSc"): 90,
    ("Degree", "BSc 3/4"): 30,
    ("Degree", "BSc 75% completed"): 30,
    ("Degree", "BTech completed with 75%"): 90,
    ("Degree", "MBA completed 50%"): 30,
    ("Expected salary", "60000 plus bonus"): 90,
    ("Degree", "High school senior"): 30,
    ("Degree", "BA, in law school"): 30,
    ("Degree", "Some college"): 90,
    ("Citizenship status", "US citizen"): 90,
    ("Visa status", "B2 now"): 30,
    ("Do you have a valid driving licence?", "Yes"): 90,
    ("Do you have a valid driving licence?", "Suspended"): 30,
    ("Do you have a PMP certification?", "Yes"): 90,
    ("Do you have a PMP certification?", "Nearly there"): 30,
    ("Do you speak Spanish?", "Fluent"): 90,
    ("Do you speak Spanish?", "Learning it"): 30,
}


def test_other_answers_need_a_new_number_of_the_rules() -> None:
    """When what code answers changes, applications that wait must be answered anew: raise
    ANSWERING_RULES together with what is written here."""
    questions = form(
        *(asked(label, "yes_no", field=label) for label in ANSWERS),
        *(asked(label, field=label) for label in TEXTS),
    )
    given: dict[str, str | None] = dict.fromkeys((*ANSWERS, *TEXTS))
    for outcome in answer_by_code(questions, PERSON, JobAsked("Example Orchard", "us")):
        match outcome:
            case Answered(question_id=label, value=TextAnswer(text=said)):
                given[label] = said
            case Answered(question_id=label, value=ChoiceAnswer(choice_ids=(said,))):
                given[label] = said
            case _:
                pass

    assert (ANSWERING_RULES, given) == (RULES, ANSWERS | TEXTS)


def test_answers_that_count_for_another_time_need_a_new_number_too() -> None:
    today = date(2026, 5, 4)
    job = JobAsked("Example Orchard", "us")
    days = {
        (label, said): last_day_in_its_application(
            asked(label), TextAnswer(text=said), job, PERSON.facts, today
        )
        - today
        for label, said in DAYS
    }

    expected = {one: timedelta(days=count) for one, count in DAYS.items()}
    assert (ANSWERING_RULES, days) == (RULES, expected)
