import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Literal

import uvicorn
from fastapi import FastAPI, Request
from starlette.datastructures import UploadFile
from starlette.responses import HTMLResponse, Response
from starlette.staticfiles import StaticFiles

from applywell.schemas.resumes import MEBIBYTE
from applywell.web.file_rules import RESUME_FILE
from applywell.web.middleware.headers import SecurityHeadersMiddleware
from applywell.web.templating import STATIC_DIRECTORY, environment
from tests.conftest import eventually

ANSWER_LIMIT_MS = 35_000
PAGE = environment.from_string("""
{% extends "app.html" %}
{% block title %}Your resume{% endblock %}
{% block head %}
{{ super() }}
<script src="/static/js/fields.js" defer></script>
<script src="/static/js/upload.js" defer></script>
{% endblock %}
{% block heading %}<h1>Your resume</h1>{% endblock %}
{% block content %}{% include form %}{% endblock %}
""")
FORM = environment.from_string("""
{% import "macros/ui.html" as ui %}
{% import "macros/forms.html" as forms %}
{% call forms.form("resume-form", "/upload", "the-token", class="panel form",
                    sends_file=true, attributes={"novalidate": ""}) %}
  {{ forms.file_field("resume", "Resume", rules, errors=errors, not_kept=not_kept,
                      saved=saved, autofocus=errors|length > 0) }}
  {{ ui.button("Send resume", busy_label="Sending") }}
{% endcall %}
""")


@dataclass
class UploadSite:
    port: int = 0
    answer: Literal["save", "refuse", "fail", "redirect", "expired"] = "save"
    next_page: Literal["open", "empty", "held"] = "open"
    saved: dict[str, str] | None = None
    may_read: asyncio.Event = field(default_factory=asyncio.Event)
    may_answer: asyncio.Event = field(default_factory=asyncio.Event)
    may_open: asyncio.Event = field(default_factory=asyncio.Event)
    received: list[tuple[str, int]] = field(default_factory=list)
    requests: int = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def page(self, request: Request, errors: tuple[str, ...] = (), not_kept: str = "") -> Response:
        context = {
            "request": request,
            "session_csrf_token": "the-token",
            "alerts_known_here": False,
            "answer_limit_ms": ANSWER_LIMIT_MS,
            "rules": RESUME_FILE,
            "errors": errors,
            "not_kept": not_kept,
            "saved": self.saved,
            "form": FORM,
        }
        shown = FORM if "hx-request" in request.headers else PAGE
        return HTMLResponse(shown.render(context), status_code=422 if errors else 200)

    async def upload(self, request: Request) -> Response:
        self.requests += 1
        await self.may_read.wait()
        async with request.form(max_part_size=20 * MEBIBYTE) as form:
            resume = form["resume"]
            assert form["csrf_token"] == "the-token"
            assert isinstance(resume, UploadFile)
            name = resume.filename or ""
            self.received.append((name, len(await resume.read())))
        await self.may_answer.wait()
        if self.answer == "refuse":
            return self.page(request, (RESUME_FILE.wrong_kind,), name)
        if self.answer == "fail":
            return HTMLResponse(
                "<p>Try again in a moment.</p>",
                status_code=503,
                headers={"HX-Retarget": "#notices", "HX-Reswap": "innerHTML"},
            )
        if self.answer in ("redirect", "expired"):
            status_code = 204 if self.answer == "redirect" else 401
            return Response(status_code=status_code, headers={"HX-Redirect": "/next"})
        return HTMLResponse('<p id="saved">Your resume is saved.</p>')

    def build(self) -> FastAPI:
        app = FastAPI()
        app.add_middleware(SecurityHeadersMiddleware)
        app.mount("/static", StaticFiles(directory=STATIC_DIRECTORY))
        app.add_api_route("/", self.page_at_rest, response_model=None)
        app.add_api_route("/next", self.open_next_page, response_model=None)
        app.add_api_route("/upload", self.upload, methods=["POST"], response_model=None)
        return app

    async def page_at_rest(self, request: Request) -> Response:
        return self.page(request)

    async def open_next_page(self) -> Response:
        if self.next_page == "empty":
            return Response(status_code=204)
        if self.next_page == "held":
            await self.may_open.wait()
        return HTMLResponse("<h1>The next step</h1>")


@asynccontextmanager
async def running_upload_site(port: int = 0) -> AsyncGenerator[UploadSite]:
    site = UploadSite()
    config = uvicorn.Config(
        site.build(),
        host="127.0.0.1",
        port=port,
        log_config=None,
        ws="none",
        timeout_graceful_shutdown=1,
    )
    server = uvicorn.Server(config)
    serving = asyncio.create_task(server.serve())

    async def started() -> bool:
        return server.started

    await eventually(started)
    site.port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield site
    finally:
        site.may_read.set()
        site.may_answer.set()
        site.may_open.set()
        server.should_exit = True
        await serving
