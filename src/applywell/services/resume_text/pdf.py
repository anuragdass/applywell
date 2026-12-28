from collections.abc import Generator, Iterator
from contextlib import contextmanager
from ctypes import byref, c_int, create_string_buffer

import pypdfium2
from pypdfium2 import raw

from applywell.schemas.resumes import ResumeLimits, ResumeProblem, UnclearPage
from applywell.services.resume_text.cleaning import clean_text
from applywell.services.resume_text.document import Document
from applywell.services.resume_text.errors import ResumeTextError
from applywell.services.resume_text.pdf_direction import get_textpage
from applywell.services.resume_text.pdf_order import read_page

_PASSWORD_ERRORS = frozenset({raw.FPDF_ERR_PASSWORD, raw.FPDF_ERR_SECURITY})
# PDFium reports a word hyphenated across two lines with this control character.
_HYPHENATED_BREAK = "\x02"


def read_pdf(data: bytes, limits: ResumeLimits) -> Document:
    with opened_pdf(data, limits) as pdf:
        return _read(pdf, limits)


@contextmanager
def opened_pdf(data: bytes, limits: ResumeLimits) -> Generator[pypdfium2.PdfDocument]:
    try:
        pdf = pypdfium2.PdfDocument(data)
        if len(pdf) > limits.max_pages:
            raise ResumeTextError(ResumeProblem.TOO_MANY_PAGES)
        yield pdf
    except pypdfium2.PdfiumError as error:
        encrypted = error.err_code in _PASSWORD_ERRORS
        problem = ResumeProblem.ENCRYPTED if encrypted else ResumeProblem.DAMAGED
        raise ResumeTextError(problem) from None


def _read(pdf: pypdfium2.PdfDocument, limits: ResumeLimits) -> Document:
    page_count = len(pdf)
    body = ""
    unclear: list[UnclearPage] = []
    links: list[str] = []
    for index in range(page_count):
        page = pdf[index]
        textpage = get_textpage(pdf, page)
        # Replaced before the layout is read, so that the next line starts a word of its own.
        stored = textpage.get_text_bounded().replace(_HYPHENATED_BREAK, "-\n")
        readings = read_page(page, textpage, stored)
        if text := clean_text(readings.stored):
            body += f"\n\n{text}" if body else text
            by_place = clean_text(readings.by_place or text)
            if by_place != text:
                start = len(body) - len(text)
                unclear.append(UnclearPage(start=start, stored=text, by_place=by_place))
        if len(body) > limits.max_characters:
            raise ResumeTextError(ResumeProblem.TOO_LARGE)
        links.extend(_links(pdf, page))
    return Document(
        format="pdf",
        body=body,
        links=tuple(links),
        page_count=page_count,
        unclear_pages=tuple(unclear),
    )


def _links(pdf: pypdfium2.PdfDocument, page: pypdfium2.PdfPage) -> Iterator[str]:
    position = c_int(0)
    link = raw.FPDF_LINK()
    while raw.FPDFLink_Enumerate(page.raw, byref(position), byref(link)):
        action = raw.FPDFLink_GetAction(link)
        if not action:
            continue
        # The length includes the closing NUL, and is zero for an action without an address.
        length = raw.FPDFAction_GetURIPath(pdf.raw, action, None, 0)
        if length:
            buffer = create_string_buffer(length)
            raw.FPDFAction_GetURIPath(pdf.raw, action, buffer, length)
            yield buffer.value.decode("utf-8", errors="replace")
