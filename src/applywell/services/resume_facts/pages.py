"""Settles which of two readings of a page is used, where its layout leaves that open.

The model only chooses: the words of both readings come from the file.
"""

import re
import secrets
from itertools import starmap
from typing import NamedTuple

from applywell.chains.page_choice import page_choice_chain
from applywell.clients.chat_model import InvalidModelAnswerError
from applywell.config import Settings
from applywell.schemas.resumes import ResumeText, UnclearPage
from applywell.services.resume_facts.asking import ResumeQuestions
from applywell.services.resume_facts.private import without_personal_details

_CELL = re.compile(r"[^\n\t]+")


class _Page(NamedTuple):
    start: int
    end: int
    stored: str
    by_place: str
    # Set where the page itself shows which reading is right.
    proven: str | None


async def with_settled_pages(
    resume: ResumeText, settings: Settings, questions: ResumeQuestions
) -> ResumeText:
    if not resume.unclear_pages:
        return resume
    pages = [_page(page) for page in resume.unclear_pages]
    by_place = await _read_better_by_place(
        {number: page for number, page in enumerate(pages, 1) if page.proven is None},
        settings,
        questions,
    )
    text = resume.text
    # From the last page back, so that the earlier places stay true.
    for number, page in reversed([*enumerate(pages, 1)]):
        chosen = page.proven or (page.by_place if number in by_place else page.stored)
        text = text[: page.start] + chosen + text[page.end :]
    return resume.model_copy(update={"text": text, "unclear_pages": ()})


async def _read_better_by_place(
    pages: dict[int, _Page], settings: Settings, questions: ResumeQuestions
) -> set[int]:
    if not pages:
        return set()
    both = "\n".join(starmap(_both_readings, pages.items()))
    try:
        choices = await questions.ask(
            page_choice_chain(settings), {"pages": both, "nonce": secrets.token_hex(8)}
        )
    except InvalidModelAnswerError:
        # The stored order is what a page without another reading gets too.
        return set()
    return {choice.page for choice in choices.pages if choice.better == "first"}


def _both_readings(number: int, page: _Page) -> str:
    # Models lean towards the first, and the reading by place is the right one more often.
    return (
        f"<page-{number}>\n<first>\n{page.by_place}\n</first>\n"
        f"<second>\n{page.stored}\n</second>\n</page-{number}>"
    )


def _page(page: UnclearPage) -> _Page:
    """A value that one reading puts beside its private label is blanked in both."""
    private_stored, private_by_place = map(_private_cells, (page.stored, page.by_place))
    private = private_stored | private_by_place
    stored = _without(private, page.stored)
    by_place = _without(private, page.by_place)
    proven = None
    if private_stored > private_by_place:
        proven = stored
    elif private_by_place > private_stored:
        proven = by_place
    return _Page(page.start, page.start + len(page.stored), stored, by_place, proven)


def _private_cells(reading: str) -> set[str]:
    kept = without_personal_details(reading)
    return {
        cell.group()
        for cell in _CELL.finditer(reading)
        if cell.group().strip() and not kept[cell.start() : cell.end()].strip()
    }


def _without(private: set[str], reading: str) -> str:
    return _CELL.sub(
        lambda cell: " " * len(cell.group()) if cell.group() in private else cell.group(),
        without_personal_details(reading),
    )
