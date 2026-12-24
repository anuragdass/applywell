from applywell.schemas.resumes import ResumeLimits, ResumeProblem, ResumeText
from applywell.services.resume_text.cleaning import with_links
from applywell.services.resume_text.document import Document
from applywell.services.resume_text.errors import ResumeTextError
from applywell.services.resume_text.pdf import read_pdf
from applywell.services.resume_text.word import read_word

ZIP_SIGNATURE = b"PK\x03\x04"
OLE_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# An encrypted .docx is an OLE container holding a stream of this name.
OLE_ENCRYPTED_STREAM = "EncryptedPackage".encode("utf-16-le")
PDF_SIGNATURE = b"%PDF-"
PDF_SIGNATURE_WINDOW = 1024


def extract_resume(data: bytes, limits: ResumeLimits) -> ResumeText:
    document = _read(data, limits)
    if not any(character.isalnum() for character in document.body):
        raise ResumeTextError(ResumeProblem.NO_TEXT)
    text = with_links(document.body, document.links)
    if len(text) > limits.max_characters:
        raise ResumeTextError(ResumeProblem.TOO_LARGE)
    return ResumeText(format=document.format, text=text, page_count=document.page_count)


def _read(data: bytes, limits: ResumeLimits) -> Document:
    if data.startswith(ZIP_SIGNATURE):
        return read_word(data, limits)
    if data.startswith(OLE_SIGNATURE):
        if OLE_ENCRYPTED_STREAM in data:
            raise ResumeTextError(ResumeProblem.ENCRYPTED)
        raise ResumeTextError(ResumeProblem.LEGACY_WORD)
    if PDF_SIGNATURE in data[:PDF_SIGNATURE_WINDOW]:
        return read_pdf(data, limits)
    raise ResumeTextError(ResumeProblem.UNSUPPORTED_TYPE)
