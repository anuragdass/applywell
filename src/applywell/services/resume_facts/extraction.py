import secrets

from applywell.chains.resume_facts import resume_facts_chain
from applywell.config import Settings
from applywell.schemas.resume_facts import CheckedResume
from applywell.schemas.resumes import ResumeText
from applywell.services.resume_facts.checking import check_answer
from applywell.services.resume_facts.errors import NoFactsFoundError, ResumeTooLongError
from applywell.services.resume_facts.numbering import numbered
from applywell.services.resume_facts.private import without_personal_details, without_statements


async def extract_resume_facts(resume: ResumeText, settings: Settings) -> CheckedResume:
    chain = resume_facts_chain(settings)
    size = len(resume.text.encode())
    if size > settings.resume_facts_max_bytes:
        raise ResumeTooLongError(size, settings.resume_facts_max_bytes)
    text = without_personal_details(resume.text)
    answer = await chain.ainvoke({"resume": numbered(text), "nonce": secrets.token_hex(8)})
    checked = check_answer(answer, text)
    if not checked.has_facts:
        raise NoFactsFoundError(checked.dropped, checked.instructions_found)
    return checked


def text_behind_evidence(resume: ResumeText) -> str:
    """The text that the facts' evidence is cut from, position by position."""
    return without_statements(without_personal_details(resume.text))
