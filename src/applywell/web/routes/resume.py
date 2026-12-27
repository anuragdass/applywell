import math
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from http import HTTPStatus
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException
from starlette.responses import RedirectResponse, Response

from applywell.db.resumes import remove_resume
from applywell.schemas.stored_resumes import ResumeSummary, safe_file_name
from applywell.services.resume_text.errors import ResumeTextError
from applywell.services.resumes import find_resume, keep_resume, skip_resume_unless_stored
from applywell.web.context import AppContext, get_context
from applywell.web.dependencies import (
    Context,
    CurrentSession,
    DatabaseSession,
    require_user_session,
)
from applywell.web.file_rules import RESUME_FILE, shown_size
from applywell.web.middleware.access import find_session, sign_in_required
from applywell.web.middleware.body_limit import UploadRefusedError
from applywell.web.resume_wording import (
    FIRST_FILE,
    NEW_FILE,
    NO_FILE,
    ONE_FILE,
    REPLACED_MEANWHILE,
    UNRECEIVED,
    failure_sentence,
    refusal_sentence,
    state_sentence,
)
from applywell.web.routes.check import path_to_check
from applywell.web.routes.setup import step_context
from applywell.web.setup_steps import RESUME, SETUP_PATH
from applywell.web.templating import templates

FORM_TEMPLATE = "partials/resume_form.html"
UPDATE_TEMPLATE = "partials/resume_update.html"
REMOVE_PATH = f"{RESUME.path}/remove"
STORED_PATH = f"{RESUME.path}/stored"
REPLACED_PATH = f"{RESUME.path}?replaced=1"


@dataclass(frozen=True)
class Refused:
    problem: str
    file_name: str = ""
    status_code: int = HTTPStatus.UNPROCESSABLE_ENTITY


def panel_fields(stored: ResumeSummary | None) -> dict[str, object]:
    return {
        "stored": stored,
        "size": shown_size(stored.size_bytes) if stored else None,
        "status": state_sentence(stored) if stored else None,
        "remove_path": REMOVE_PATH,
        "continue_path": SETUP_PATH,
        "stored_path": STORED_PATH,
        "send": NEW_FILE if stored else FIRST_FILE,
    }


def skip_path_for(stored: ResumeSummary | None) -> str | None:
    return None if stored else RESUME.skip_path


async def resume_page(
    request: Request,
    context: AppContext,
    account_id: UUID,
    refused: Refused | None = None,
    notice: str | None = None,
) -> Response:
    stored = await find_resume(account_id, database=context.database)
    replaces_only_the_form = refused is not None and "hx-request" in request.headers
    fields: dict[str, object] = {
        **panel_fields(stored),
        "check_path": await path_to_check(account_id, stored, context.database),
        "notice": notice,
        "rules": RESUME_FILE,
        "not_kept": safe_file_name(refused.file_name) if refused else "",
    }
    errors: dict[str, tuple[str, ...]] = {"resume": (refused.problem,)} if refused else {}
    return templates.TemplateResponse(
        request,
        FORM_TEMPLATE if replaces_only_the_form else RESUME.template,
        step_context(RESUME, errors, fields, skip_path_for(stored)),
        status_code=refused.status_code if refused else HTTPStatus.OK,
    )


class UploadRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[object, object, Response]]:
        handle = super().get_route_handler()

        async def handle_upload(request: Request) -> Response:
            try:
                return await handle(request)
            except UploadRefusedError as error:
                refused = Refused(refusal_sentence(error), status_code=error.status_code)
                response = await refused_page(request, refused)
                if error.retry_after_seconds is not None:
                    response.headers["Retry-After"] = str(math.ceil(error.retry_after_seconds))
                return response
            except RequestValidationError:
                return await refused_page(request, Refused(UNRECEIVED))
            except HTTPException as error:
                if error.status_code != HTTPStatus.BAD_REQUEST:
                    raise
                return await refused_page(request, Refused(UNRECEIVED))

        return handle_upload


async def refused_page(request: Request, refused: Refused) -> Response:
    account_id = require_user_session(request).account.id
    return await resume_page(request, get_context(request), account_id, refused)


router = APIRouter()
uploads = APIRouter(route_class=UploadRoute)


@router.get(RESUME.path)
async def show_resume(
    request: Request, context: Context, user: CurrentSession, replaced: bool = False
) -> Response:
    notice = REPLACED_MEANWHILE if replaced else None
    return await resume_page(request, context, user.account.id, notice=notice)


@router.get(STORED_PATH)
async def show_stored_resume(
    request: Request, context: Context, user: CurrentSession, shown: bool
) -> Response:
    stored = await find_resume(user.account.id, database=context.database)
    changed = shown != (stored is not None)
    if changed:
        headers = {"HX-Retarget": "#stored-resume", "HX-Reswap": "outerHTML"}
    elif stored:
        headers = {"HX-Retarget": "#stored-resume-details", "HX-Reswap": "innerHTML"}
    else:
        headers = {"HX-Reswap": "none"}
    fields = {
        **panel_fields(stored),
        "check_path": await path_to_check(user.account.id, stored, context.database),
        "changed": changed,
        "skip_path": skip_path_for(stored),
    }
    return templates.TemplateResponse(
        request, UPDATE_TEMPLATE, {**fields, "step": RESUME}, headers=headers
    )


@uploads.post(RESUME.path, form_limits={"max_files": 4, "max_fields": 4, "max_part_size": 1024})
async def submit_resume(
    request: Request,
    context: Context,
    user: CurrentSession,
    resume: Annotated[list[UploadFile] | None, File()] = None,
) -> Response:
    # The file may have taken minutes to arrive, and the person may have signed out meanwhile.
    if await find_session(request) is None:
        return sign_in_required(request)
    account_id = user.account.id
    if not resume or len(resume) > 1:
        refused = Refused(ONE_FILE if resume else NO_FILE)
        return await resume_page(request, context, account_id, refused)
    [upload] = resume
    name = upload.filename or ""
    content = await upload.read()
    await upload.close()
    if not content:
        return await resume_page(request, context, account_id, Refused(RESUME_FILE.empty, name))
    try:
        await keep_resume(account_id, name, content, database=context.database)
    except ResumeTextError as error:
        refused = Refused(failure_sentence(error.problem), name)
        return await resume_page(request, context, account_id, refused)
    if "hx-request" in request.headers:
        return Response(status_code=204, headers={"HX-Redirect": SETUP_PATH})
    return RedirectResponse(SETUP_PATH, status_code=303)


@router.post(RESUME.skip_path)
async def skip_resume(context: Context, user: CurrentSession) -> Response:
    await skip_resume_unless_stored(user.account.id, database=context.database)
    return RedirectResponse(SETUP_PATH, status_code=303)


@router.post(REMOVE_PATH)
async def delete_resume(
    user: CurrentSession, session: DatabaseSession, resume_id: Annotated[UUID, Form()]
) -> Response:
    removed = await remove_resume(session, user.account.id, resume_id)
    return RedirectResponse(RESUME.path if removed else REPLACED_PATH, status_code=303)
