"""A page that behaves as the application pages of Greenhouse do, for tests to fill in."""

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from urllib.parse import parse_qs

from playwright.async_api import BrowserContext, Route
from pydantic import JsonValue

ADDRESS = "https://job-boards.greenhouse.io/embed/job_app?for=acme&token=42"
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


class PracticeForm:
    """Answers for the employer's servers. No request leaves the browser."""

    def __init__(self, parts: Sequence[Mapping[str, JsonValue]]) -> None:
        self._parts = parts
        self.uploads: list[bytes] = []
        self.takes_uploads = True

    async def serve(self, context: BrowserContext) -> None:
        await context.route("**/*", self._answer)

    async def _answer(self, route: Route) -> None:
        address = route.request.url
        if address == ADDRESS:
            await route.fulfill(content_type="text/html", body=self._page())
        elif address.startswith("https://uploads.practice.test/"):
            self.uploads.append(route.request.post_data_buffer or b"")
            status = 200 if self.takes_uploads else 500
            await route.fulfill(status=status, headers={"Access-Control-Allow-Origin": "*"})
        elif address.startswith("https://lists.practice.test/"):
            await self._search(route)
        else:
            await route.abort()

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
        return page.replace("__FORM__", json.dumps(self._parts)).replace("__SCRIPT__", script)


def _term(query: str) -> str:
    return parse_qs(query).get("term", [""])[0].casefold()
