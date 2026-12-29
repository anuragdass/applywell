import logging
import math
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from enum import StrEnum
from http import HTTPStatus
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import AwareDatetime
from starlette.exceptions import HTTPException
from starlette.responses import RedirectResponse, Response

from applywell.db.resumes import remove_resume
from applywell.schemas.scans import ScanReading, ScanToRead
from applywell.schemas.stored_resumes import ReadAgainOutcome, ResumeSummary, safe_file_name
from applywell.services.rate_limit import AttemptLimitsUnavailableError, TooManyAttemptsError
from applywell.services.resume_text.errors import ResumeTextError
from applywell.services.resumes import (
    find_resume,
    keep_resume,
    read_resume_again,
    skip_resume_unless_stored,
)
from applywell.services.scan_permissions import (
    OtherRecipientError,
    allow_and_read_scan,
    find_scan_reading,
)
from applywell.web.context import AppContext, get_context
from applywell.web.dependencies import (
    Context,
    CurrentSession,
    DatabaseSession,
    require_user_session,
)
from applywell.web.file_rules import RESUME_FILE, shown_size
from applywell.web.journey import SETUP_PATH, Journey, journey_of
from applywell.web.middleware.access import find_session, sign_in_required
from applywell.web.middleware.body_limit import UploadRefusedError
from applywell.web.resume_wording import (
    ADDED_FILE,
    FIRST_FILE,
    NEW_FILE,
    NO_FILE,
    NOT_READ_OTHER_RECIPIENT,
    NOT_READ_OUTDATED,
    NOT_READ_REMOVED,
    NOT_READ_REPLACED,
    ONE_FILE,
    ONLY_WAY_ON,
    READ_AGAIN,
    READ_AGAIN_NOT_COUNTED,
    READ_AGAIN_SAYS,
    REPLACED_MEANWHILE,
    UNRECEIVED,
    SendWords,
    failure_sentence,
    refusal_sentence,
    scan_sentence,
    state_sentence,
    too_many_sentence,
)
from applywell.web.routes.check import resume_profile_link
from applywell.web.routes.setup import step_context
from applywell.web.setup_steps import RESUME
from applywell.web.templating import templates

logger = logging.getLogger(__name__)

FORM_TEMPLATE = "partials/resume_form.html"
UPDATE_TEMPLATE = "partials/resume_update.html"
RESUME_ROUTE = f"/{RESUME.key}"


class PageNotice(StrEnum):
    NOT_REMOVED = "not_removed"
    NOT_READ_REPLACED = "not_read_replaced"
    NOT_READ_OUTDATED = "not_read_outdated"
    NOT_READ_REMOVED = "not_read_removed"
    NOT_READ_OTHER_RECIPIENT = "not_read_other_recipient"


NOTICES = {
    PageNotice.NOT_REMOVED: REPLACED_MEANWHILE,
    PageNotice.NOT_READ_REPLACED: NOT_READ_REPLACED,
    PageNotice.NOT_READ_OUTDATED: NOT_READ_OUTDATED,
    PageNotice.NOT_READ_REMOVED: NOT_READ_REMOVED,
    PageNotice.NOT_READ_OTHER_RECIPIENT: NOT_READ_OTHER_RECIPIENT,
}
READ_AGAIN_NOTICES = {
    ReadAgainOutcome.REPLACED: PageNotice.NOT_READ_REPLACED,
    ReadAgainOutcome.OUTDATED: PageNotice.NOT_READ_OUTDATED,
    ReadAgainOutcome.REMOVED: PageNotice.NOT_READ_REMOVED,
}


@dataclass(frozen=True)
class Refused:
    problem: str
    file_name: str = ""
    status_code: int = HTTPStatus.UNPROCESSABLE_ENTITY


@dataclass(frozen=True)
class Notice:
    message: str
    status_code: int = HTTPStatus.OK
    # Whether it speaks of a stored resume, and is left out when that no longer fits.
    of_stored: bool | None = None


def send_words(
    stored: ResumeSummary | None, scan: ScanReading | None, *, first_file: SendWords
) -> SendWords:
    if stored is None:
        return first_file
    needs_another_file = stored.failure and not scan and not stored.can_be_read_again
    return ONLY_WAY_ON if needs_another_file else NEW_FILE


async def panel_fields(
    context: AppContext, journey: Journey, account_id: UUID
) -> dict[str, object]:
    stored = await find_resume(account_id, database=context.database)
    scan = (
        await find_scan_reading(account_id, database=context.database, settings=context.settings)
        if stored and stored.is_scan
        else None
    )
    path = journey.path_of(RESUME)
    in_setup = journey is Journey.SETUP
    return {
        "stored": stored,
        "profile_link": await resume_profile_link(account_id, stored, context.database),
        "scan": scan,
        "scan_says": scan_sentence(scan) if scan else None,
        "read_scan_path": f"{path}/read-scan",
        "size": shown_size(stored.size_bytes) if stored else None,
        "status": state_sentence(stored) if stored else None,
        "remove_path": f"{path}/remove",
        "continue_path": journey if in_setup else None,
        "stored_path": f"{path}/stored",
        "read_again_path": f"{path}/read-again",
        "read_again": READ_AGAIN,
        "read_again_says": READ_AGAIN_SAYS,
        "send": send_words(stored, scan, first_file=FIRST_FILE if in_setup else ADDED_FILE),
    }


async def resume_page(
    request: Request,
    context: AppContext,
    account_id: UUID,
    refused: Refused | None = None,
    notice: Notice | None = None,
) -> Response:
    journey = journey_of(request)
    panel = await panel_fields(context, journey, account_id)
    has_resume = panel["stored"] is not None
    replaces_only_the_form = refused is not None and "hx-request" in request.headers
    fields: dict[str, object] = {
        **panel,
        "notice": notice.message if notice and notice.of_stored in (None, has_resume) else None,
        "rules": RESUME_FILE,
        "not_kept": safe_file_name(refused.file_name) if refused else "",
    }
    errors: dict[str, tuple[str, ...]] = {"resume": (refused.problem,)} if refused else {}
    answered = refused or notice
    # Named, so that the answer still finds its place when the form that sent it was drawn again.
    retarget = {"HX-Retarget": f"#{RESUME.key}-form", "HX-Reswap": "outerHTML"}
    return templates.TemplateResponse(
        request,
        FORM_TEMPLATE if replaces_only_the_form else RESUME.template,
        step_context(journey, RESUME, errors, fields, can_skip=not has_resume),
        status_code=answered.status_code if answered else HTTPStatus.OK,
        headers=retarget if replaces_only_the_form else None,
    )


def notice_path(journey: Journey, notice: PageNotice) -> str:
    return f"{journey.path_of(RESUME)}?notice={notice}"


def ask_to_wait(response: Response, seconds: float) -> None:
    response.headers["Retry-After"] = str(math.ceil(seconds))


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
                    ask_to_wait(response, error.retry_after_seconds)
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
steps = APIRouter()
uploads = APIRouter(route_class=UploadRoute)


@steps.get(RESUME_ROUTE)
async def show_resume(
    request: Request, context: Context, user: CurrentSession, notice: PageNotice | None = None
) -> Response:
    said = None
    if notice:
        said = Notice(NOTICES[notice], of_stored=notice is not PageNotice.NOT_READ_REMOVED)
    return await resume_page(request, context, user.account.id, notice=said)


@steps.get(f"{RESUME_ROUTE}/stored")
async def show_stored_resume(
    request: Request,
    context: Context,
    user: CurrentSession,
    shown: bool,
) -> Response:
    journey = journey_of(request)
    panel = await panel_fields(context, journey, user.account.id)
    has_resume = panel["stored"] is not None
    changed = shown != has_resume
    if changed:
        headers = {"HX-Retarget": "#stored-resume", "HX-Reswap": "outerHTML"}
    elif has_resume:
        headers = {"HX-Retarget": "#stored-resume-details", "HX-Reswap": "innerHTML"}
    else:
        headers = {"HX-Reswap": "none"}
    fields = {
        **panel,
        "changed": changed,
        "skip_path": None if has_resume else journey.skip_path_of(RESUME),
    }
    return templates.TemplateResponse(
        request, UPDATE_TEMPLATE, {**fields, "step": RESUME}, headers=headers
    )


@uploads.post(RESUME_ROUTE, form_limits={"max_files": 4, "max_fields": 4, "max_part_size": 1024})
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
    saved_path = journey_of(request).path_after_saving(RESUME)
    if "hx-request" in request.headers:
        return Response(status_code=204, headers={"HX-Redirect": saved_path})
    return RedirectResponse(saved_path, status_code=303)


@router.post(f"{SETUP_PATH}{RESUME_ROUTE}/skip")
async def skip_resume(context: Context, user: CurrentSession) -> Response:
    await skip_resume_unless_stored(user.account.id, database=context.database)
    return RedirectResponse(SETUP_PATH, status_code=303)


@steps.post(f"{RESUME_ROUTE}/remove")
async def delete_resume(
    request: Request,
    user: CurrentSession,
    session: DatabaseSession,
    resume_id: Annotated[UUID, Form()],
) -> Response:
    journey = journey_of(request)
    removed = await remove_resume(session, user.account.id, resume_id)
    path = journey.path_of(RESUME) if removed else notice_path(journey, PageNotice.NOT_REMOVED)
    return RedirectResponse(path, status_code=303)


@steps.post(f"{RESUME_ROUTE}/read-again")
async def ask_to_read_again(
    request: Request,
    context: Context,
    user: CurrentSession,
    resume_id: Annotated[UUID, Form()],
    uploaded_at: Annotated[AwareDatetime, Form()],
) -> Response:
    account_id = user.account.id
    if refused := await refusal_to_count(request, context, account_id):
        return refused
    outcome = await read_resume_again(account_id, resume_id, uploaded_at, database=context.database)
    return after_asking(request, READ_AGAIN_NOTICES.get(outcome))


@steps.post(f"{RESUME_ROUTE}/read-scan")
async def allow_and_ask_to_read_scan(
    request: Request, context: Context, user: CurrentSession, form: Annotated[ScanToRead, Form()]
) -> Response:
    account_id = user.account.id
    if refused := await refusal_to_count(request, context, account_id):
        return refused
    try:
        outcome = await allow_and_read_scan(
            account_id,
            form,
            database=context.database,
            settings=context.settings,
        )
    except OtherRecipientError:
        return after_asking(request, PageNotice.NOT_READ_OTHER_RECIPIENT)
    return after_asking(request, READ_AGAIN_NOTICES.get(outcome))


async def refusal_to_count(
    request: Request, context: AppContext, account_id: UUID
) -> Response | None:
    try:
        await context.attempt_limits.count_resume_reading(account_id)
    except TooManyAttemptsError as limit:
        sentence = too_many_sentence(limit.retry_after_seconds)
        too_many = Notice(sentence, HTTPStatus.TOO_MANY_REQUESTS)
        response = await resume_page(request, context, account_id, notice=too_many)
        ask_to_wait(response, limit.retry_after_seconds)
        return response
    except AttemptLimitsUnavailableError as error:
        logger.warning("Reading again refused: the attempt could not be counted (%s)", error)
        uncounted = Notice(READ_AGAIN_NOT_COUNTED, HTTPStatus.SERVICE_UNAVAILABLE)
        return await resume_page(request, context, account_id, notice=uncounted)
    return None


def after_asking(request: Request, notice: PageNotice | None) -> Response:
    journey = journey_of(request)
    path = notice_path(journey, notice) if notice else journey.path_of(RESUME)
    return RedirectResponse(path, status_code=303)
