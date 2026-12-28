"""Writes a resume as a PDF of one column, and proves that its text can be read again."""

import asyncio
import unicodedata
from pathlib import Path
from typing import Final

from fpdf import FPDF
from fpdf.enums import XPos, YPos

from applywell.schemas.resume_document import (
    ContactDetail,
    EntrySection,
    ListSection,
    ResumeDocument,
    ResumeEntry,
)
from applywell.services.resume_text import ResumeTextError, read_resume

_FONTS: Final = Path(__file__).with_name("resume_fonts")
_FAMILY: Final = "NotoSans"
_OTHER_SCRIPTS: Final = "NotoSansDevanagari"
_MARGIN_MM: Final = 18
_NAME_POINTS: Final = 20
_HEADING_POINTS: Final = 12
_TEXT_POINTS: Final = 10
_LINE_MM: Final = 5
_NAME_LINE_MM: Final = 10
_GAP_MM: Final = 2.5
_POINT_INDENT_MM: Final = 4
_SEPARATOR: Final = "  |  "
_BETWEEN_NAMES: Final = ", "
_BULLET: Final = "\u2022"
_LAYOUT: Final = frozenset(f"{_SEPARATOR}{_BETWEEN_NAMES}{_BULLET}")
_DARK: Final = (24, 24, 27)
_MUTED: Final = (82, 82, 91)


class ResumeNotWritableError(Exception):
    """Its text cannot be read again as it is, for example for want of a font for its script."""

    def __init__(self) -> None:
        super().__init__("the text of the resume does not come out of the PDF as it went in")


async def write_resume_pdf(document: ResumeDocument) -> bytes:
    """Of words that `prove_resume_pdf` has found writable before."""
    return await asyncio.to_thread(_written, document)


async def prove_resume_pdf(document: ResumeDocument) -> None:
    try:
        read = await read_resume(await write_resume_pdf(document))
    except ResumeTextError as error:
        raise ResumeNotWritableError from error
    if not _says_everything(read.text, document):
        raise ResumeNotWritableError


def _says_everything(read: str, document: ResumeDocument) -> bool:
    return _letters(read) == _letters("".join(document.texts()))


def _letters(text: str) -> str:
    """Without what only the layout adds, such as the ends of lines."""
    normal = unicodedata.normalize("NFKC", text)
    return "".join(letter for letter in normal if letter not in _LAYOUT and not letter.isspace())


def _written(document: ResumeDocument) -> bytes:
    pdf = _blank(document)
    pdf.set_font(_FAMILY, "B", _NAME_POINTS)
    _line(pdf, document.name, height=_NAME_LINE_MM)
    _contact(pdf, document.contact)
    for section in document.sections:
        _heading(pdf, section.heading)
        match section:
            case EntrySection():
                for entry in section.entries:
                    _entry(pdf, entry)
            case ListSection(in_one_line=True):
                _text(pdf, _BETWEEN_NAMES.join(section.items))
            case ListSection():
                for item in section.items:
                    _point(pdf, item)
    return bytes(pdf.output())


def _blank(document: ResumeDocument) -> FPDF:
    pdf = FPDF(format=document.paper)
    for family in (_FAMILY, _OTHER_SCRIPTS):
        pdf.add_font(family, "", _FONTS / f"{family}-Regular.ttf")
        pdf.add_font(family, "B", _FONTS / f"{family}-Bold.ttf")
    pdf.set_fallback_fonts([_OTHER_SCRIPTS])
    pdf.set_text_shaping(use_shaping_engine=True)
    pdf.set_margin(_MARGIN_MM)
    pdf.c_margin = 0
    pdf.set_title(document.name)
    pdf.set_author(document.name)
    pdf.set_text_color(*_DARK)
    pdf.add_page()
    return pdf


def _contact(pdf: FPDF, details: tuple[ContactDetail, ...]) -> None:
    pdf.set_font(_FAMILY, "", _TEXT_POINTS)
    pdf.set_text_color(*_MUTED)
    for place, detail in enumerate(details):
        if place:
            separator = pdf.get_string_width(_SEPARATOR)
            if pdf.get_x() + separator + pdf.get_string_width(detail.text) > pdf.w - pdf.r_margin:
                pdf.ln(_LINE_MM)
            else:
                pdf.write(_LINE_MM, _SEPARATOR)
        pdf.write(_LINE_MM, detail.text, link=detail.address or "")
    pdf.ln(_LINE_MM)
    pdf.set_text_color(*_DARK)


def _heading(pdf: FPDF, heading: str) -> None:
    _keep_together(pdf, lines=4)
    pdf.ln(_GAP_MM)
    pdf.set_font(_FAMILY, "B", _HEADING_POINTS)
    _line(pdf, heading, height=_LINE_MM + 1)
    pdf.set_draw_color(*_MUTED)
    pdf.line(pdf.l_margin, pdf.get_y(), pdf.w - pdf.r_margin, pdf.get_y())
    pdf.ln(_GAP_MM / 2)


def _entry(pdf: FPDF, entry: ResumeEntry) -> None:
    _keep_together(pdf, lines=3)
    pdf.set_font(_FAMILY, "B", _TEXT_POINTS)
    _line(pdf, entry.title)
    if about := _SEPARATOR.join(filter(None, (*entry.details, entry.period))):
        pdf.set_text_color(*_MUTED)
        _text(pdf, about)
        pdf.set_text_color(*_DARK)
    for point in entry.points:
        _point(pdf, point)
    pdf.ln(_GAP_MM / 2)


def _point(pdf: FPDF, text: str) -> None:
    pdf.set_font(_FAMILY, "", _TEXT_POINTS)
    _keep_together(pdf, lines=1)
    pdf.cell(_POINT_INDENT_MM, _LINE_MM, _BULLET)
    pdf.set_left_margin(_MARGIN_MM + _POINT_INDENT_MM)
    _line(pdf, text)
    pdf.set_left_margin(_MARGIN_MM)
    pdf.set_x(_MARGIN_MM)


def _text(pdf: FPDF, text: str) -> None:
    pdf.set_font(_FAMILY, "", _TEXT_POINTS)
    _line(pdf, text)


def _line(pdf: FPDF, text: str, *, height: float = _LINE_MM) -> None:
    pdf.multi_cell(0, height, text, align="L", new_x=XPos.LMARGIN, new_y=YPos.NEXT)


def _keep_together(pdf: FPDF, *, lines: int) -> None:
    if pdf.will_page_break(lines * _LINE_MM):
        pdf.add_page()
