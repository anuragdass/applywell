"""Reads a resume that holds no text from pictures of its pages.

Nothing can prove what was copied, so it is shown to the person as such.
"""

from base64 import b64encode

from applywell.chains.page_copy import page_copy_chain
from applywell.config import Settings
from applywell.schemas.resumes import ResumeLimits, ResumeProblem, ResumeText
from applywell.services.resume_facts.asking import ResumeQuestions
from applywell.services.resume_facts.errors import NoFactsFoundError, TooManyPagesToCopyError
from applywell.services.resume_text import ResumeTextError, picture_resume
from applywell.services.resume_text.cleaning import clean_text


async def copy_scanned_resume(
    content: bytes, settings: Settings, questions: ResumeQuestions
) -> ResumeText:
    """Only for a PDF whose owner allowed the vision model to see it."""
    max_pages = settings.resume_picture_max_pages
    try:
        pictures = await picture_resume(content, ResumeLimits(max_pages=max_pages))
    except ResumeTextError as error:
        if error.problem is ResumeProblem.TOO_MANY_PAGES:
            raise TooManyPagesToCopyError(max_pages) from None
        raise
    chain = page_copy_chain(settings)
    pages: list[str] = []
    # One after another, since several pictures at once pass what a free plan allows in a minute.
    for picture in pictures.pages:
        copy = await questions.ask(chain, {"picture": b64encode(picture).decode()})
        if text := clean_text("\n".join(copy.lines)):
            pages.append(text)
    if not pages:
        raise NoFactsFoundError((), instructions_found=False)
    return ResumeText(format="pdf", text="\n\n".join(pages), page_count=len(pictures.pages))
