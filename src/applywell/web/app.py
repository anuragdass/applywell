import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator, Callable

from fastapi import Depends, FastAPI
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.staticfiles import StaticFiles

from applywell import PRODUCT_NAME
from applywell.db.accounts import AccountNotFoundError
from applywell.db.job_decisions import JobNotFoundError
from applywell.schemas.application_answers import PERSON_TEXT_MAX_LENGTH
from applywell.schemas.career import HIGHLIGHTS_MAX_CHARACTERS
from applywell.schemas.recruiter_emails import BODY_MAX_LENGTH, SUBJECT_MAX_LENGTH
from applywell.services.applications import ApplicationNotFoundError
from applywell.services.open_jobs import NoMarketsChosenError
from applywell.services.skill_plans import TooManyPlansError
from applywell.web.application_paths import APPLICATIONS_PATH, EMAIL_PATH
from applywell.web.career_form import NAME_BOXES, NAMES_FORM_MAX_LENGTH
from applywell.web.career_page import ADD_PATH
from applywell.web.context import AppContext
from applywell.web.dependencies import verify_csrf_token
from applywell.web.errors import register_error_handlers
from applywell.web.file_rules import RESUME_FILE
from applywell.web.journey import Journey
from applywell.web.middleware.access import AccessMiddleware, handle_missing_account
from applywell.web.middleware.body_limit import BodyLimitMiddleware, PathLimit, UploadLimit
from applywell.web.middleware.headers import SecurityHeadersMiddleware
from applywell.web.routes import (
    account_links,
    add,
    alerts,
    applications,
    auth,
    autopilot,
    change_email,
    check,
    companies,
    correct,
    events,
    gallery,
    given_answers,
    health,
    insights,
    interview,
    jobs,
    live_view,
    mailbox,
    overview,
    profile,
    recruiter_emails,
    resume,
    resume_choice,
    sending,
    settings,
    setup,
    skills,
)
from applywell.web.setup_steps import JOB_PREFERENCES, RESUME
from applywell.web.templating import STATIC_DIRECTORY

MAX_BODY_BYTES = 16 * 1024
MAX_UPLOAD_BYTES = RESUME_FILE.max_bytes + MAX_BODY_BYTES
# Room for the longest job preferences in a script that is sent as nine bytes a letter.
MAX_JOB_PREFERENCES_BYTES = 128 * 1024
# The longest points of a job, at twelve bytes a letter; the rest of the form is small.
MAX_JOB_FORM_BYTES = HIGHLIGHTS_MAX_CHARACTERS * 12 + MAX_BODY_BYTES
# Room for as many of the longest names as one form takes, at nine bytes a letter.
MAX_NAMES_FORM_BYTES = NAMES_FORM_MAX_LENGTH * 9 + MAX_BODY_BYTES
# Room for ten of the longest answers, at nine bytes a letter.
MAX_APPLICATION_FORM_BYTES = 10 * PERSON_TEXT_MAX_LENGTH * 9 + MAX_BODY_BYTES
MAX_EMAIL_FORM_BYTES = (SUBJECT_MAX_LENGTH + BODY_MAX_LENGTH) * 12 + MAX_BODY_BYTES

logger = logging.getLogger(__name__)


def create_app(context: AppContext, stop_server: Callable[[], None]) -> FastAPI:
    def stop_if_failed(task: asyncio.Task[None]) -> None:
        if task.cancelled() or task.exception() is None:
            return
        logger.critical(
            "A background task of the server failed, stopping the server",
            exc_info=task.exception(),
        )
        stop_server()

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        context.presence.start()
        listening = asyncio.create_task(context.listener.run())
        listening.add_done_callback(stop_if_failed)
        making_keys = asyncio.create_task(
            context.alerts.make_local_keys(context.listener.connected)
        )
        making_keys.add_done_callback(stop_if_failed)
        try:
            yield
        finally:
            context.broker.close()
            context.presence.stop()
            listening.cancel()
            making_keys.cancel()
            await asyncio.wait([listening, making_keys])
            await context.redis.aclose()
            await context.viewers.aclose()
            await context.alerts.aclose()
            await context.database.dispose()

    app = FastAPI(
        title=PRODUCT_NAME,
        lifespan=lifespan,
        dependencies=[Depends(verify_csrf_token)],
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.context = context
    app.add_middleware(
        BodyLimitMiddleware,
        max_body_bytes=MAX_BODY_BYTES,
        upload=UploadLimit(
            frozenset(journey.path_of(RESUME) for journey in Journey), MAX_UPLOAD_BYTES
        ),
        long_forms=(
            *(
                PathLimit(journey.path_of(JOB_PREFERENCES), MAX_JOB_PREFERENCES_BYTES)
                for journey in Journey
            ),
            PathLimit(correct.CORRECT_PATH, MAX_JOB_FORM_BYTES),
            PathLimit(ADD_PATH.format(kind="job"), MAX_JOB_FORM_BYTES),
            PathLimit(f"{APPLICATIONS_PATH}/{{job_id:uuid}}", MAX_APPLICATION_FORM_BYTES),
            PathLimit(applications.CHANGE_PATH, MAX_APPLICATION_FORM_BYTES),
            PathLimit(EMAIL_PATH.format(job_id="{job_id:uuid}"), MAX_EMAIL_FORM_BYTES),
            *(PathLimit(ADD_PATH.format(kind=kind), MAX_NAMES_FORM_BYTES) for kind in NAME_BOXES),
        ),
    )
    app.add_middleware(AccessMiddleware)
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=list(context.settings.allowed_hosts),
        www_redirect=False,
    )
    app.add_middleware(SecurityHeadersMiddleware)
    register_error_handlers(app)
    app.add_exception_handler(AccountNotFoundError, handle_missing_account)
    app.add_exception_handler(JobNotFoundError, jobs.handle_missing_job)
    app.add_exception_handler(ApplicationNotFoundError, jobs.handle_missing_job)
    app.add_exception_handler(NoMarketsChosenError, jobs.handle_no_markets)
    app.add_exception_handler(TooManyPlansError, skills.handle_too_many_plans)
    app.mount("/static", StaticFiles(directory=STATIC_DIRECTORY), name="static")
    # The pages with a word in their address stand before those that take any id in its place.
    for module in (
        auth,
        account_links,
        change_email,
        overview,
        profile,
        companies,
        jobs,
        insights,
        recruiter_emails,
        applications,
        sending,
        resume_choice,
        interview,
        live_view,
        given_answers,
        skills,
        add,
        check,
        correct,
        setup,
        resume,
        events,
        health,
        settings,
        mailbox,
        alerts,
        autopilot,
    ):
        app.include_router(module.router)
    for journey in Journey:
        for steps in (setup.steps, resume.steps, resume.uploads):
            app.include_router(steps, prefix=journey)
    if context.settings.debug:
        app.include_router(gallery.router)
    return app
