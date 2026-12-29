"""What an open page is told when it would show something else by now."""

from pydantic import BaseModel
from starlette.requests import Request
from starlette.responses import Response

from applywell.web.templating import templates


class ShownPage(BaseModel):
    """What the page knows of itself, sent back with each question for news."""

    seen: str
    told: bool = False


def page_news(request: Request, shown: ShownPage, seen_now: str) -> Response:
    """Asked for at the address of the page with "/news" after it. The news is taken back once the
    page is right again."""
    has_changed = seen_now != shown.seen
    if has_changed == shown.told:
        return Response(status_code=204)
    return templates.TemplateResponse(
        request,
        "partials/page_news.html",
        {"has_changed": has_changed, "page_path": request.url.path.removesuffix("/news")},
    )
