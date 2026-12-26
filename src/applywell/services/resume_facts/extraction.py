import secrets
from asyncio import get_running_loop, sleep

from applywell.chains.resume_facts import resume_facts_chain
from applywell.chains.resume_items import resume_items_chain
from applywell.clients.chat_model import InvalidModelAnswerError, QuotaUsedUpError
from applywell.config import Settings
from applywell.schemas.resume_answer import ResumeItems
from applywell.schemas.resume_facts import CheckedResume
from applywell.schemas.resumes import ResumeLimits, ResumeText
from applywell.services.resume_facts.checking import ResumeCheck
from applywell.services.resume_facts.errors import NoFactsFoundError, ResumeTooLongError
from applywell.services.resume_facts.numbering import numbered
from applywell.services.resume_facts.private import without_personal_details, without_statements

# A limit that asks for longer is left to the next reading.
LONGEST_SHORT_WAIT_SECONDS = 60


async def extract_resume_facts(resume: ResumeText, settings: Settings) -> CheckedResume:
    # The file may already have taken as long as reading one is allowed to.
    left = settings.slow_task_deadline_seconds - ResumeLimits().timeout_seconds
    give_up_at = get_running_loop().time() + left
    chain = resume_facts_chain(settings)
    size = len(resume.text.encode())
    if size > settings.resume_facts_max_bytes:
        raise ResumeTooLongError(size, settings.resume_facts_max_bytes)
    text = without_personal_details(resume.text)
    answer = await chain.ainvoke({"resume": numbered(text), "nonce": secrets.token_hex(8)})
    check = ResumeCheck(answer, text)
    checked = check.finish(await _items_of(check.skill_lines, settings, give_up_at))
    if not checked.has_facts:
        raise NoFactsFoundError(checked.dropped, checked.instructions_found)
    return checked


async def _items_of(lines: str, settings: Settings, give_up_at: float) -> ResumeItems | None:
    if not lines:
        return None
    chain = resume_items_chain(settings)
    inputs = {"lines": lines, "nonce": secrets.token_hex(8)}
    try:
        try:
            return await chain.ainvoke(inputs)
        except QuotaUsedUpError as error:
            # The first answer is in memory, so a short limit costs less to wait out here.
            wait = error.wait_seconds
            if wait is None or wait > LONGEST_SHORT_WAIT_SECONDS:
                raise
            if get_running_loop().time() + wait + settings.llm_timeout_seconds >= give_up_at:
                raise
            await sleep(wait)
            return await chain.ainvoke(inputs)
    except InvalidModelAnswerError:
        # The other facts are proven and kept; the check counts the lists as not read.
        return None


def text_behind_evidence(resume: ResumeText) -> str:
    """The text that the facts' evidence is cut from, position by position."""
    return without_statements(without_personal_details(resume.text))
