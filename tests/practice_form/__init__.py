"""A page that behaves as the application pages of Greenhouse do, for tests to fill in."""

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs

from playwright.async_api import BrowserContext, Route
from pydantic import JsonValue

from applywell.schemas.job_boards import JobBoardAddress

ACME = JobBoardAddress(platform="greenhouse", name="acme")
ADDRESS = "https://job-boards.greenhouse.io/embed/job_app?for=acme&token=42"
SUBMIT_ADDRESS = "https://boards.greenhouse.io/embed/acme/jobs/42"
CONFIRMATION_ADDRESS = "https://job-boards.greenhouse.io/embed/job_app/confirmation"
# The addresses are those of real employers, so a test browser must not be able to reach them.
OFFLINE = ["--host-resolver-rules=MAP * ~NOTFOUND"]
_FOLDER = Path(__file__).parent
_LISTS: Mapping[str, Sequence[str]] = {
    "schools": ("Boston College", "Boston University", "Other"),
    "degrees": ("Bachelor's Degree", "Master's Degree"),
    "disciplines": ("Computer Science", "Computer Science and Law", "Other"),
    "places": (
        "Boston, England, United Kingdom",
        "Boston, Massachusetts, United States",
        "Hyderabad, Andhra Pradesh, India",
        "Hyderabad, Telangana, India",
        "Kolkata, West Bengal, India",
        "Kolkata, West Bengal, India",
    ),
}


@dataclass(frozen=True)
class Answer:
    status: int = 200
    body: JsonValue = None


class PracticeForm:
    """Answers for the employer's servers. No request leaves the browser."""

    def __init__(self, parts: Sequence[Mapping[str, JsonValue]]) -> None:
        self.parts = parts
        self.uploads: list[bytes] = []
        self.takes_uploads = True
        self.sends: dict[str, JsonValue] = {
            "disabled": False,
            "silent": False,
            "unknown": False,
            "times": 1,
        }
        self.applications: list[bytes] = []
        self.answer: Answer | None = Answer()
        self.answers = True
        self.has_form = True
        self.before_answering: Callable[[], Awaitable[None]] | None = None

    async def serve(self, context: BrowserContext) -> None:
        await context.route("**/*", self._answer)

    async def _answer(self, route: Route) -> None:
        address = route.request.url
        if address == ADDRESS:
            page = self._page() if self.has_form else "<p>This job is closed.</p>"
            await route.fulfill(content_type="text/html", body=page)
        elif address.startswith("https://uploads.practice.test/"):
            self.uploads.append(route.request.post_data_buffer or b"")
            status = 200 if self.takes_uploads else 500
            await route.fulfill(status=status, headers={"Access-Control-Allow-Origin": "*"})
        elif address == SUBMIT_ADDRESS:
            await self._take(route)
        elif address.startswith(CONFIRMATION_ADDRESS):
            await route.fulfill(content_type="text/html", body="<p>Thank you for applying.</p>")
        elif address.startswith("https://lists.practice.test/"):
            await self._search(route)
        else:
            await route.abort()

    async def _take(self, route: Route) -> None:
        """Without an answer, the connection breaks after the application has arrived."""
        self.applications.append(route.request.post_data_buffer or b"")
        if self.before_answering:
            await self.before_answering()
        if not self.answers:
            return
        if self.answer is None:
            await route.abort()
            return
        await route.fulfill(
            status=self.answer.status,
            json=self.answer.body,
            headers={"Access-Control-Allow-Origin": "*"},
        )

    async def _search(self, route: Route) -> None:
        path, _, query = route.request.url.removeprefix("https://lists.practice.test/").partition(
            "?"
        )
        term = _term(query)
        found = [name for name in _LISTS[path] if term in name.casefold() and "," not in term]
        await route.fulfill(json=found, headers={"Access-Control-Allow-Origin": "*"})

    def _page(self) -> str:
        page = (_FOLDER / "page.html").read_text("utf-8")
        script = (_FOLDER / "page.js").read_text("utf-8")
        page = page.replace("__FORM__", json.dumps(self.parts))
        return page.replace("__SENDS__", json.dumps(self.sends)).replace("__SCRIPT__", script)


def _term(query: str) -> str:
    return parse_qs(query).get("term", [""])[0].casefold()
