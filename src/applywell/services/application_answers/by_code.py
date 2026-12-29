"""The first pass over a form: what needs no judgement is settled, the rest is handed on."""

from applywell.schemas.application_answers import (
    Answered,
    ChoiceAnswer,
    ForTheModel,
    ForThePerson,
    LeftEmpty,
    QuestionOutcome,
)
from applywell.schemas.application_forms import ApplicationForm, Question
from applywell.services.application_answers.applicant import Applicant
from applywell.services.application_answers.contact import (
    asks_for_the_resume,
    copy_answer,
    is_only_copied,
    lacks_the_level_of_a_degree,
)
from applywell.services.application_answers.from_profile import answer_from_profile
from applywell.services.application_answers.topics import topic_for_the_person
from applywell.services.application_answers.work_permission import JobAsked, find_permission

_KINDS_FOR_THE_MODEL = ("short_text", "long_text", "single_choice", "multiple_choice", "yes_no")


def answer_by_code(
    form: ApplicationForm, applicant: Applicant, job: JobAsked
) -> tuple[QuestionOutcome, ...]:
    return tuple(_settle(question, applicant, job) for question in form.questions)


def _settle(question: Question, applicant: Applicant, job: JobAsked) -> QuestionOutcome:
    if question.kind == "hidden":
        return LeftEmpty(question_id=question.id)
    if copied := copy_answer(question, applicant):
        return copied
    if permitted := _work_permission(question, applicant, job):
        return permitted
    topic = topic_for_the_person(question, job.company)
    if topic is None and question.kind in _KINDS_FOR_THE_MODEL and not is_only_copied(question):
        known = answer_from_profile(question, applicant.facts, company=job.company)
        return known or ForTheModel(question_id=question.id)
    # Even where these are optional, nobody wants to apply without them and not know it.
    if (
        question.required
        or asks_for_the_resume(question)
        or lacks_the_level_of_a_degree(question, applicant)
    ):
        return ForThePerson(question_id=question.id, topic=topic)
    return LeftEmpty(question_id=question.id)


def _work_permission(question: Question, applicant: Applicant, job: JobAsked) -> Answered | None:
    # Longer choices can claim more than yes or no, such as "No, I am a citizen".
    if question.kind != "yes_no":
        return None
    found = find_permission(question, job, applicant.single_facts)
    if found is None:
        return None
    wanted = "yes" if found.answer else "no"
    [choice] = [one for one in question.choices if one.label.casefold() == wanted]
    return Answered(
        question_id=question.id,
        value=ChoiceAnswer(choice_ids=(choice.id,)),
        origin="profile",
        fact_ids=(found.fact_id,),
    )
