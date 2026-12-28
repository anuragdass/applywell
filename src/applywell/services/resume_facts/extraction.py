import secrets

from applywell.chains.resume_facts import resume_facts_chain
from applywell.chains.resume_items import resume_items_chain
from applywell.clients.chat_model import InvalidModelAnswerError
from applywell.config import Settings
from applywell.schemas.resume_answer import ResumeItems
from applywell.schemas.resume_facts import CheckedResume
from applywell.schemas.resumes import ResumeText
from applywell.services.quoting.numbering import numbered
from applywell.services.resume_facts.asking import ResumeQuestions
from applywell.services.resume_facts.checking import ResumeCheck
from applywell.services.resume_facts.errors import NoFactsFoundError, ResumeTooLongError
from applywell.services.resume_facts.private import without_personal_details, without_statements


async def extract_resume_facts(
    resume: ResumeText, settings: Settings, questions: ResumeQuestions | None = None
) -> CheckedResume:
    """`questions` are given by a reading that has asked the model before."""
    questions = questions or ResumeQuestions(settings)
    chain = resume_facts_chain(settings)
    require_readable_length(resume, settings)
    text = without_personal_details(resume.text)
    answer = await questions.ask(chain, {"resume": numbered(text), "nonce": secrets.token_hex(8)})
    check = ResumeCheck(answer, text)
    checked = check.finish(await _items_of(check.skill_lines, settings, questions))
    if not checked.has_facts:
        raise NoFactsFoundError(checked.dropped, checked.instructions_found)
    return checked


def require_readable_length(resume: ResumeText, settings: Settings) -> None:
    size = len(resume.text.encode())
    if size > settings.resume_facts_max_bytes:
        raise ResumeTooLongError(size, settings.resume_facts_max_bytes)


async def _items_of(
    lines: str, settings: Settings, questions: ResumeQuestions
) -> ResumeItems | None:
    if not lines:
        return None
    try:
        return await questions.ask(
            resume_items_chain(settings), {"lines": lines, "nonce": secrets.token_hex(8)}
        )
    except InvalidModelAnswerError:
        # The other facts are proven and kept; the check counts the lists as not read.
        return None


def text_behind_evidence(resume: ResumeText) -> str:
    """The text that the facts' evidence is cut from, position by position."""
    return without_statements(without_personal_details(resume.text))
