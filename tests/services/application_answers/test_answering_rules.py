from applywell.db.applications import ANSWERING_RULES
from applywell.schemas.application_answers import Answered, ChoiceAnswer, TextAnswer
from applywell.schemas.career import Certification, Job, Language, Skill
from applywell.schemas.profile import Residence, WorkEligibility
from applywell.schemas.resume_facts import PartialDate
from applywell.services.application_answers import JobAsked, answer_by_code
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
    fact(WorkEligibility.for_market("us", authorized=True, needs_sponsorship=False)),
)
RULES = "5"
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
