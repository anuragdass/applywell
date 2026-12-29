import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Query, Request
from starlette.responses import RedirectResponse, Response

from applywell.db.connection import Database
from applywell.schemas.application_answers import GivenChoices, GivenText
from applywell.services.applications import (
    AnswerForAllJobs,
    forget_answer_for_all_jobs,
    list_answers_for_all_jobs,
)
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.hidden_characters import clean_text
from applywell.web.page_news import ShownPage, page_news
from applywell.web.profile_view import GIVEN_PATH
from applywell.web.templating import templates

REMOVE_PATH: Final = GIVEN_PATH + "/{question_key}/remove"
NEWS_PATH: Final = GIVEN_PATH + "/news"
REMOVED: Final = "The answer is removed. An application that used it asks you again."

router = APIRouter()


@dataclass(frozen=True)
class RememberedAnswer:
    element_id: str
    label: str
    lines: tuple[str, ...] = field(repr=False)
    remove_path: str
    still_counts: bool


def remembered(answer: AnswerForAllJobs) -> RememberedAnswer:
    given = answer.given
    match given.value:
        case GivenText(text=text):
            lines = tuple(text.splitlines())
        case GivenChoices(labels=labels):
            lines = labels
    return RememberedAnswer(
        element_id=f"answer-{given.question_key[:16]}",
        label=clean_text(given.label),
        lines=tuple(filter(None, map(clean_text, lines))),
        remove_path=REMOVE_PATH.format(question_key=given.question_key),
        still_counts=answer.still_counts,
    )


async def _remembered_by(account_id: UUID, database: Database) -> tuple[RememberedAnswer, ...]:
    given = await list_answers_for_all_jobs(
        account_id, today=datetime.now(UTC).date(), database=database
    )
    return tuple(map(remembered, given))


def _version(answers: Sequence[RememberedAnswer]) -> str:
    said = [f"{one.element_id} {one.still_counts} {json.dumps(one.lines)}" for one in answers]
    return sha256("\n".join(said).encode()).hexdigest()


@router.get(GIVEN_PATH)
async def show_given_answers(
    request: Request, context: Context, user: CurrentSession, removed: bool = False
) -> Response:
    answers = await _remembered_by(user.account.id, context.database)
    return templates.TemplateResponse(
        request,
        "given_answers.html",
        {
            "answers": answers,
            "news_path": NEWS_PATH,
            "shown": {"seen": _version(answers)},
            "said": REMOVED if removed else None,
        },
    )


@router.get(NEWS_PATH)
async def show_given_answers_news(
    request: Request,
    context: Context,
    user: CurrentSession,
    shown: Annotated[ShownPage, Query()],
) -> Response:
    answers = await _remembered_by(user.account.id, context.database)
    return page_news(request, shown, _version(answers))


@router.post(REMOVE_PATH)
async def remove_given_answer(
    context: Context, user: CurrentSession, question_key: str
) -> Response:
    await forget_answer_for_all_jobs(user.account.id, question_key, database=context.database)
    return RedirectResponse(f"{GIVEN_PATH}?removed=true", status_code=303)
