import logging
from dataclasses import replace
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Form, HTTPException, Request
from pydantic import BaseModel, ValidationError
from starlette.responses import FileResponse, RedirectResponse, Response

from applywell import PRODUCT_NAME
from applywell.clients.web_push import PushError, PushGoneError, PushLaterError
from applywell.schemas.accounts import LiveSession
from applywell.schemas.push import PushSubscription, VapidKeys
from applywell.services.account_paths import ALERTS_PATH
from applywell.services.accounts import SessionEndedError
from applywell.services.push_alerts import AlertsNotOnError, OtherKeysError
from applywell.services.rate_limit import AttemptLimitsUnavailableError, TooManyAttemptsError
from applywell.services.time_in_words import wait_in_words
from applywell.web.alerts_page import alerts_page, remember_browser
from applywell.web.context import AppContext
from applywell.web.cookies import alerts_browser
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.middleware.access import SERVICE_WORKER_PATH, sign_in_required
from applywell.web.settings_answers import (
    SET_UP_AGAIN,
    Done,
    SettingsNotice,
    notice_of,
    path_after,
)
from applywell.web.templating import STATIC_DIRECTORY

logger = logging.getLogger(__name__)
router = APIRouter()


KEYS_CHANGED = replace(SET_UP_AGAIN, status_code=409)
GONE = SettingsNotice(
    "Alerts had stopped working in this browser, so the test was not sent. Turn them on again.",
    tone="warning",
    status_code=409,
)
NOT_TURNED_ON = SettingsNotice("Alerts were not turned on. Try again.", status_code=409)
NOT_ON = SettingsNotice(
    "Alerts are not on in this browser. Turn them on, then try again.", status_code=409
)
REFUSED = SettingsNotice(
    "The test alert could not be sent: the browser's alert service refused it. Turn alerts off "
    "and on again, then try once more.",
    status_code=502,
)
NOT_ANSWERED = "The test alert could not be sent: the browser's alert service did not take it."
NOT_COUNTED = SettingsNotice("The test alert was not sent. Try again in a moment.", status_code=503)
UNKNOWN_SERVICE = SettingsNotice(
    f"Alerts were not turned on: this browser uses an alert service that {PRODUCT_NAME} does not "
    "know. Use a current Chrome, Edge, Firefox or Safari.",
    status_code=422,
)


class SubscriptionForm(BaseModel):
    endpoint: str = ""
    p256dh: str = ""
    auth: str = ""
    server_key: str = ""


def subscription_of(form: SubscriptionForm) -> PushSubscription | None:
    try:
        return PushSubscription(endpoint=form.endpoint, p256dh=form.p256dh, auth=form.auth)
    except ValidationError:
        return None


async def offered_keys(context: AppContext) -> VapidKeys:
    keys = await context.alerts.keys()
    if keys is None:
        raise HTTPException(status_code=404)
    return keys


@router.get(ALERTS_PATH)
async def show_alerts(
    request: Request, context: Context, user: CurrentSession, done: str = ""
) -> Response:
    return await alerts_page(request, context, user, notice_of(done))


@router.post(ALERTS_PATH)
async def turn_alerts_on(
    request: Request,
    context: Context,
    user: CurrentSession,
    form: Annotated[SubscriptionForm, Form()],
) -> Response:
    keys = await offered_keys(context)
    subscription = subscription_of(form)
    if subscription is None:
        return await alerts_page(request, context, user, UNKNOWN_SERVICE)
    if form.server_key != keys.server_key:
        return await alerts_page(request, context, user, KEYS_CHANGED)
    browser = alerts_browser(request)
    if browser is None:
        return await alerts_page(request, context, user, NOT_TURNED_ON)
    try:
        await context.alerts.turn_on(user, subscription, keys, browser)
    except SessionEndedError:
        return sign_in_required(request)
    response = RedirectResponse(ALERTS_PATH, status_code=303)
    remember_browser(response, context, browser)
    return response


@router.post(f"{ALERTS_PATH}/renew")
async def renew_alerts(
    context: Context,
    request: Request,
    user: CurrentSession,
    form: Annotated[SubscriptionForm, Form()],
) -> Response:
    keys = await offered_keys(context)
    response = Response(status_code=204)
    subscription = subscription_of(form)
    browser = alerts_browser(request)
    if browser:
        if subscription and form.server_key == keys.server_key:
            await context.alerts.renew(user.account.id, subscription, keys, browser)
        remember_browser(response, context, browser)
    return response


async def problem_sending_a_test(
    context: AppContext, user: LiveSession, keys: VapidKeys, browser: UUID | None
) -> SettingsNotice | None:
    try:
        await context.attempt_limits.count_test_alert(user.account.id)
        await context.alerts.send_test(user.account.id, keys, browser)
    except TooManyAttemptsError as limit:
        wait = limit.retry_after_seconds
        message = f"Too many test alerts. Try again in {wait_in_words(wait)}."
        return SettingsNotice(message, status_code=429, retry_after_seconds=wait)
    except AttemptLimitsUnavailableError as error:
        logger.warning("A test alert was not sent: it could not be counted (%s)", error)
        return NOT_COUNTED
    except AlertsNotOnError:
        return NOT_ON
    except OtherKeysError:
        return KEYS_CHANGED
    except PushError as error:
        return push_problem(error)
    return None


def push_problem(error: PushError) -> SettingsNotice:
    if isinstance(error, PushGoneError):
        return GONE
    logger.warning("A test alert was not sent: %s", error)
    if not isinstance(error, PushLaterError):
        return REFUSED
    wait = error.retry_after_seconds
    when = f"in {wait_in_words(wait)}" if wait else "in a moment"
    message = f"{NOT_ANSWERED} Try again {when}."
    return SettingsNotice(message, status_code=503, retry_after_seconds=wait)


@router.post(f"{ALERTS_PATH}/test")
async def send_test_alert(request: Request, context: Context, user: CurrentSession) -> Response:
    keys = await offered_keys(context)
    if problem := await problem_sending_a_test(context, user, keys, alerts_browser(request)):
        return await alerts_page(request, context, user, problem)
    return RedirectResponse(path_after(Done.SENT), status_code=303)


@router.post(f"{ALERTS_PATH}/off")
async def turn_alerts_off(request: Request, context: Context) -> Response:
    if browser := alerts_browser(request):
        await context.alerts.forget_browser(browser)
    return RedirectResponse(path_after(Done.OFF), status_code=303)


@router.post(f"{ALERTS_PATH}/email")
async def turn_email_alerts_on(context: Context, user: CurrentSession) -> Response:
    if not context.settings.confirms_addresses:
        raise HTTPException(status_code=404)
    await context.alerts.email_too(user.account.id)
    return RedirectResponse(path_after(Done.BY_EMAIL), status_code=303)


@router.post(f"{ALERTS_PATH}/email/off")
async def turn_email_alerts_off(context: Context, user: CurrentSession) -> Response:
    await context.alerts.email_no_more(user.account.id)
    return RedirectResponse(path_after(Done.NOT_BY_EMAIL), status_code=303)


# A failed press leaves its address in the bar, and opening it again has to lead somewhere.
@router.get(f"{ALERTS_PATH}/test")
@router.get(f"{ALERTS_PATH}/off")
@router.get(f"{ALERTS_PATH}/email")
@router.get(f"{ALERTS_PATH}/email/off")
async def back_to_alerts() -> Response:
    return RedirectResponse(ALERTS_PATH, status_code=303)


@router.get(SERVICE_WORKER_PATH)
async def serve_service_worker() -> Response:
    return FileResponse(
        STATIC_DIRECTORY / "service-worker.js",
        media_type="text/javascript",
        headers={"Cache-Control": "no-cache"},
    )
