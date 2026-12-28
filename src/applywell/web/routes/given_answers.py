from dataclasses import dataclass, field
from typing import Final

from fastapi import APIRouter, Request
from starlette.responses import RedirectResponse, Response

from applywell.schemas.application_answers import GivenAnswer, GivenChoices, GivenText
from applywell.services.applications import (
    forget_answer_for_all_jobs,
    list_answers_for_all_jobs,
)
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.hidden_characters import clean_text
from applywell.web.profile_view import GIVEN_PATH
from applywell.web.templating import templates

REMOVE_PATH: Final = GIVEN_PATH + "/{question_key}/remove"
REMOVED: Final = "The answer is removed. An application that used it asks you again."

router = APIRouter()


@dataclass(frozen=True)
class RememberedAnswer:
    element_id: str
    label: str
    lines: tuple[str, ...] = field(repr=False)
    remove_path: str


def remembered(answer: GivenAnswer) -> RememberedAnswer:
    match answer.value:
        case GivenText(text=text):
            lines = tuple(text.splitlines())
        case GivenChoices(labels=labels):
            lines = labels
    return RememberedAnswer(
        element_id=f"answer-{answer.question_key[:16]}",
        label=clean_text(answer.label),
        lines=tuple(filter(None, map(clean_text, lines))),
        remove_path=REMOVE_PATH.format(question_key=answer.question_key),
    )


@router.get(GIVEN_PATH)
async def show_given_answers(
    request: Request, context: Context, user: CurrentSession, removed: bool = False
) -> Response:
    given = await list_answers_for_all_jobs(user.account.id, database=context.database)
    return templates.TemplateResponse(
        request,
        "given_answers.html",
        {
            "answers": tuple(map(remembered, given)),
            "said": REMOVED if removed else None,
        },
    )


@router.post(REMOVE_PATH)
async def remove_given_answer(
    context: Context, user: CurrentSession, question_key: str
) -> Response:
    await forget_answer_for_all_jobs(user.account.id, question_key, database=context.database)
    return RedirectResponse(f"{GIVEN_PATH}?removed=true", status_code=303)
