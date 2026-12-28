from dataclasses import dataclass
from http import HTTPStatus

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from applywell import PRODUCT_NAME
from applywell.db.connection import DATABASE_UNAVAILABLE
from applywell.web.middleware.headers import SECURITY_HEADERS
from applywell.web.templating import templates


@dataclass(frozen=True)
class ErrorPage:
    title: str
    message: str


ERROR_PAGES = {
    403: ErrorPage(
        "That did not go through", "This page was out of date. Reload it and try again."
    ),
    404: ErrorPage("Page not found", "There is nothing at this address."),
    422: ErrorPage("That did not go through", "Something in the request was not valid. Try again."),
    503: ErrorPage(
        "Temporarily unavailable",
        f"{PRODUCT_NAME} could not reach its database. Try again in a moment.",
    ),
}
GENERIC_ERROR_PAGE = ErrorPage(
    "Something went wrong", "The request could not be completed. Try again."
)


class AccessFormRejectedError(Exception):
    pass


def error_response(request: Request, status_code: int, page: ErrorPage | None = None) -> Response:
    page = page or ERROR_PAGES.get(status_code, GENERIC_ERROR_PAGE)
    if "hx-request" not in request.headers:
        return templates.TemplateResponse(
            request, "error.html", {"page": page}, status_code=status_code
        )
    target, template = "#notices", "partials/request_error.html"
    # While the database is away the status panel would be stale, so the error replaces it.
    # Not for a press: the next refresh of the panel would take away what says that it failed.
    if (
        status_code == HTTPStatus.SERVICE_UNAVAILABLE
        and request.method == "GET"
        and request.url.path.startswith("/agent/")
    ):
        target, template = "#agent-status", "partials/status_unavailable.html"
    return templates.TemplateResponse(
        request,
        template,
        {"page": page},
        status_code=status_code,
        headers={"HX-Retarget": target, "HX-Reswap": "innerHTML"},
    )


async def handle_http_error(request: Request, error: Exception) -> Response:
    if not isinstance(error, HTTPException):
        raise error
    response = error_response(request, error.status_code)
    response.headers.update(error.headers or {})
    return response


async def handle_invalid_request(request: Request, _: Exception) -> Response:
    return error_response(request, 422)


async def handle_rejected_access_form(request: Request, _: Exception) -> Response:
    # The rest of the address stays: it can hold the link that the person opened from an email.
    again = request.url.include_query_params(retry=1)
    return RedirectResponse(f"{again.path}?{again.query}", status_code=303)


async def handle_database_unavailable(request: Request, _: Exception) -> Response:
    return error_response(request, 503)


async def handle_unexpected_error(request: Request, _: Exception) -> Response:
    response = error_response(request, 500)
    response.headers.update(SECURITY_HEADERS)
    return response


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(HTTPException, handle_http_error)
    app.add_exception_handler(RequestValidationError, handle_invalid_request)
    app.add_exception_handler(AccessFormRejectedError, handle_rejected_access_form)
    for error_type in DATABASE_UNAVAILABLE:
        app.add_exception_handler(error_type, handle_database_unavailable)
    app.add_exception_handler(Exception, handle_unexpected_error)
