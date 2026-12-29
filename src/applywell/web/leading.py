"""Leading the browser from what it asked for to another page."""

from starlette.requests import Request
from starlette.responses import RedirectResponse, Response


def lead_to(request: Request, path: str) -> Response:
    """A part of a page cannot be redirected: htmx would put the other page inside the open one."""
    if "hx-request" in request.headers:
        return Response(status_code=204, headers={"HX-Redirect": path})
    return RedirectResponse(path, status_code=303)
