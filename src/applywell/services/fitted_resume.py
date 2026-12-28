"""What a resume fitted to a job says, made from the confirmed facts of the person."""

import hashlib
from collections.abc import Sequence
from typing import Final

from applywell.schemas.career import Job
from applywell.schemas.profile import ConfirmedFact, JobPreferences, Markets, WorkEligibility
from applywell.schemas.resume_document import ResumeDocument
from applywell.schemas.stored_resumes import NewResume, ResumeFile
from applywell.schemas.tailoring import Tailoring
from applywell.services.resume_document import resume_document
from applywell.services.resume_pdf import write_resume_pdf

_NOT_IN_A_RESUME: Final = (JobPreferences, Markets, WorkEligibility)


def source_key(email: str, facts: Sequence[ConfirmedFact]) -> str:
    """Another one as soon as anything changes that a resume can say."""
    said = sorted(
        f"{fact.id} {fact.value.model_dump_json()}"
        for fact in facts
        if not isinstance(fact.value, _NOT_IN_A_RESUME)
    )
    return hashlib.sha256("\n".join((email, *said)).encode()).hexdigest()


def tailored(facts: Sequence[ConfirmedFact], tailoring: Tailoring) -> tuple[ConfirmedFact, ...]:
    """The same facts, none left out, as the fitted resume shows them."""
    places = {fact_id: place for place, fact_id in enumerate(tailoring.first_skills)}
    in_order = sorted(facts, key=lambda fact: places.get(fact.id, len(places)))
    return tuple(_with_its_points(fact, tailoring) for fact in in_order)


def fitted_document(
    email: str, facts: Sequence[ConfirmedFact], tailoring: Tailoring
) -> ResumeDocument:
    return resume_document(email, tailored(facts, tailoring))


def resume_file_name(document: ResumeDocument) -> str:
    return f"{document.name} - Resume.pdf"


async def resume_file(document: ResumeDocument) -> ResumeFile:
    """Under a name that an employer can tell from others."""
    file = NewResume(
        format="pdf",
        file_name=resume_file_name(document),
        content=await write_resume_pdf(document),
    )
    return ResumeFile.model_validate(file)


def _with_its_points(fact: ConfirmedFact, tailoring: Tailoring) -> ConfirmedFact:
    if not isinstance(fact.value, Job):
        return fact
    first = [text for job_id, text in tailoring.first_points if job_id == fact.id]
    places = {text: place for place, text in enumerate(first)}
    in_order = sorted(fact.value.highlights, key=lambda text: places.get(text, len(places)))
    reworded = {
        one.original: one.text
        for one in tailoring.rewordings
        if one.wanted and one.job_id == fact.id
    }
    points = tuple(reworded.get(text, text) for text in in_order)
    return fact.model_copy(update={"value": fact.value.model_copy(update={"highlights": points})})
