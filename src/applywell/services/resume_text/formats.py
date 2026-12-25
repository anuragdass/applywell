from applywell.schemas.resumes import ResumeFormat, ResumeProblem
from applywell.services.resume_text.errors import ResumeTextError

ZIP_SIGNATURE = b"PK\x03\x04"
OLE_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# An encrypted .docx is an OLE container holding a stream of this name.
OLE_ENCRYPTED_STREAM = "EncryptedPackage".encode("utf-16-le")
PDF_SIGNATURE = b"%PDF-"
PDF_SIGNATURE_WINDOW = 1024


def recognise_format(data: bytes) -> ResumeFormat:
    if data.startswith(ZIP_SIGNATURE):
        return "docx"
    if data.startswith(OLE_SIGNATURE):
        if OLE_ENCRYPTED_STREAM in data:
            raise ResumeTextError(ResumeProblem.ENCRYPTED)
        raise ResumeTextError(ResumeProblem.LEGACY_WORD)
    if PDF_SIGNATURE in data[:PDF_SIGNATURE_WINDOW]:
        return "pdf"
    raise ResumeTextError(ResumeProblem.UNSUPPORTED_TYPE)
