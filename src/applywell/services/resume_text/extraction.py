from applywell.schemas.resumes import ResumeLimits, ResumeProblem, ResumeText
from applywell.services.resume_text.cleaning import with_links
from applywell.services.resume_text.document import Document
from applywell.services.resume_text.errors import ResumeTextError
from applywell.services.resume_text.formats import recognise_format
from applywell.services.resume_text.pdf import read_pdf
from applywell.services.resume_text.word import read_word


def extract_resume(data: bytes, limits: ResumeLimits) -> ResumeText:
    document = _read(data, limits)
    if not any(character.isalnum() for character in document.body):
        raise ResumeTextError(ResumeProblem.NO_TEXT)
    text = with_links(document.body, document.links)
    if len(text) > limits.max_characters:
        raise ResumeTextError(ResumeProblem.TOO_LARGE)
    return ResumeText(
        format=document.format,
        text=text,
        page_count=document.page_count,
        unclear_pages=document.unclear_pages,
    )


def _read(data: bytes, limits: ResumeLimits) -> Document:
    reader = {"pdf": read_pdf, "docx": read_word}[recognise_format(data)]
    return reader(data, limits)
