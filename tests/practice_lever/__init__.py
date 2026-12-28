"""A page that behaves as the application pages of Lever do, for tests to read and fill in."""

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from html import escape
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import BrowserContext, Route
from pydantic import JsonValue

from applywell.schemas.job_boards import JobBoardAddress
from applywell.schemas.place_names import folded_place_name

ACME = JobBoardAddress(platform="lever", name="acme", region="global")
JOB_ID = "0c6f1f6e-1111-4222-8333-944455556666"
ADDRESS = f"https://jobs.lever.co/acme/{JOB_ID}/apply"
CONFIRMATION_ADDRESS = f"https://jobs.lever.co/acme/{JOB_ID}/thanks"
CARD = "cards[7b0f7a52-1111-4222-8333-944455556666]"
SURVEY = "surveysResponses[5a0f7a52-1111-4222-8333-944455556666][responses]"
_SCRIPT = (Path(__file__).parent / "page.js").read_text("utf-8")
_MARK = '<span class="required">✱</span>'
_PLACES = (
    "Austin, TX, USA",
    "Austin, MN, USA",
    "Bengaluru, Bengaluru Urban, Karnataka, IND",
    "Bengaluru, Bangalore, Karnataka, IND",
    "Hyderabad, Telangana, IND",
    "Hyderabad, Sindh, PAK",
    "Hyder\u0101b\u0101d, Telang\u0101na, IND",
    "Kolkata, West Bengal, IND",
    "Kolkata, Bengal, IND",
    "Kolkata, Kakdwip, South 24 Parganas, West Bengal, IND",
    "New York, NY, USA",
    "New York, USA",
)


def asked(label: str, controls: str, *, required: bool = False, hint: str = "") -> str:
    """One question, as the page wraps it."""
    mark = _MARK if required else ""
    described = f'<p class="description">{escape(hint)}</p>' if hint else ""
    return (
        '<li class="application-question"><div class="application-label">'
        f'<div class="text">{escape(label)}{mark}</div>{described}</div>'
        f'<div class="application-field{" required-field" if required else ""}">{controls}</div>'
        "</li>"
    )


def line(name: str, *, kind: str = "text", required: bool = False, more: str = "") -> str:
    needed = "required" if required else ""
    return f'<input type="{kind}" name="{name}" {needed} {more}>'


def paragraph(name: str, *, required: bool = False) -> str:
    return f'<textarea name="{name}" {"required" if required else ""}></textarea>'


def menu(name: str, options: Sequence[str], *, required: bool = False) -> str:
    offered = "".join(f'<option value="{escape(one)}">{escape(one)}</option>' for one in options)
    needed = "required" if required else ""
    return f'<select name="{name}" {needed}><option value="">Select...</option>{offered}</select>'


def boxes(
    name: str,
    options: Sequence[str],
    *,
    kind: str = "radio",
    required: bool = False,
    beside: str = "",
) -> str:
    """`beside` is one more choice, as the page writes it."""
    needed = "required" if required and kind == "radio" else ""
    offered = "".join(
        f'<li><label><input type="{kind}" name="{name}" value="{escape(one)}" {needed}>'
        f'<span class="application-answer-alternative">{escape(one)}</span></label></li>'
        for one in options
    )
    return f"<ul>{offered}{beside}</ul>"


def section(heading: str, *parts: str, more: str = "", words: str = "") -> str:
    said = f"<p>{escape(words)}</p>" if words else ""
    return f'<div class="section {more}"><h4>{escape(heading)}</h4>{said}{"".join(parts)}</div>'


PRONOUNS = asked(
    "Pronouns",
    boxes(
        "pronouns",
        ("She/her", "They/them"),
        kind="checkbox",
        beside='<li><label><input type="checkbox" value="Custom" id="customPronounsOption">'
        '<span class="application-answer-alternative">Custom</span></label>'
        '<input type="text" name="pronouns" id="customPronounsTextField" maxlength="40"'
        ' style="display:none"></li>',
    ),
)
CONSENT = (
    '<div class="section"><ul><li class="application-question"><div class="application-field">'
    '<label><input type="hidden" name="consent[marketing]" value="0">'
    '<input type="checkbox" name="consent[marketing]" value="1">'
    '<p class="application-answer-alternative">Acme may write to me about other jobs</p>'
    "</label></div></li></ul></div>"
)
COMMENTS = (
    '<div class="section"><label for="additional-information"><h4>Additional information</h4>'
    '</label><div class="application-additional"><textarea name="comments"'
    ' id="additional-information" placeholder="Add a cover letter."></textarea></div></div>'
)
_RESUME = asked(
    "Resume/CV",
    '<input type="file" name="resume" id="resume-upload-input" style="opacity:0">'
    '<span class="resume-upload-working" style="display:none">Analyzing resume...</span>'
    '<span class="resume-upload-success" style="display:none">'
    '<div class="resume-upload-label">Success!</div></span>'
    '<span class="resume-upload-failure" style="display:none">'
    '<div class="resume-upload-label">Couldn\'t read it.</div></span>',
    required=True,
)
_PLACE = asked(
    "Current location",
    '<input type="text" name="location" id="location-input" class="location-input">'
    '<input type="hidden" name="selectedLocation" id="selected-location">'
    '<div class="dropdown-container" style="display:none"><div class="dropdown-results"></div>'
    '<div class="dropdown-loading-results" style="display:none">Loading</div></div>',
)
_STANDARD = (
    _RESUME,
    asked("Full name", line("name", required=True), required=True),
    asked("Email", line("email", kind="email", required=True), required=True),
    asked("Phone", line("phone")),
    _PLACE,
    asked("Current company", line("org")),
)


def application_page(*sections: str, sends: Mapping[str, JsonValue] | None = None) -> str:
    behaviour = json.dumps({"captcha": "passes", "times": 1} | dict(sends or {}))
    return f"""<!doctype html>
<html lang="en">
  <head><meta charset="utf-8"><title>Practice application</title>
  <style>
    .hidden {{ display: none; }}
    .resume-upload-label {{ position: absolute; }}
    h4, .application-answer-alternative, option {{ text-transform: uppercase; }}
  </style></head>
  <body>
    <form id="application-form" enctype="multipart/form-data" method="POST">
      {section("Submit your application", *_STANDARD)}
      {"".join(sections)}
      <input type="hidden" name="h-captcha-response" id="hcaptchaResponseInput">
      <button type="submit" id="hcaptchaSubmitBtn" class="hidden"></button>
      <button type="button" id="btn-submit">Submit application</button>
    </form>
    <script>const SENDS = {behaviour};</script>
    <script>{_SCRIPT}</script>
  </body>
</html>"""


class PracticeLever:
    """Answers for the servers of Lever. No request leaves the browser."""

    def __init__(self, *sections: str) -> None:
        self.sections = sections
        self.sends: dict[str, JsonValue] = {}
        self.has_form = True
        self.read_from_resume: dict[str, str] | None = {}
        self.uploads: list[bytes] = []
        self.place_search_seconds = 0.0
        self.applications: list[bytes] = []
        self.status = 302
        self.leads_to: str | None = CONFIRMATION_ADDRESS
        self.answers = True
        self.before_answering: Callable[[], Awaitable[None]] | None = None

    async def serve(self, context: BrowserContext) -> None:
        await context.route("**/*", self._answer)

    async def _answer(self, route: Route) -> None:
        request = route.request
        path = urlsplit(request.url).path
        if request.url == ADDRESS and request.method == "GET":
            page = application_page(*self.sections, sends=self.sends)
            await _show(route, page if self.has_form else "<p>This job is closed.</p>")
        elif request.url == ADDRESS:
            await self._take(route)
        elif path == "/parseResume":
            self.uploads.append(request.post_data_buffer or b"")
            read = self.read_from_resume
            await route.fulfill(status=500 if read is None else 200, json=read)
        elif path == "/searchLocations":
            text = parse_qs(urlsplit(request.url).query)["text"][0].casefold()
            await asyncio.sleep(self.place_search_seconds)
            found = [name for name in _PLACES if text in folded_place_name(name)]
            await route.fulfill(json=[{"name": name} for name in found])
        elif request.url == CONFIRMATION_ADDRESS:
            await _show(route, "<h3>Application submitted!</h3>")
        elif "hcaptcha.com" in request.url:
            await _show(route, "<p>Which of these is a tree?</p>")
        else:
            await route.abort()

    async def _take(self, route: Route) -> None:
        """Without an answer, the connection breaks after the application has arrived."""
        self.applications.append(route.request.post_data_buffer or b"")
        if self.before_answering:
            await self.before_answering()
        if not self.answers:
            await route.abort()
            return
        headers = {"Location": self.leads_to} if self.leads_to else {}
        await route.fulfill(status=self.status, headers=headers, body="")


async def _show(route: Route, page: str) -> None:
    await route.fulfill(content_type="text/html; charset=utf-8", body=page)
