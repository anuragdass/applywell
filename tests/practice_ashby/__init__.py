"""An invented job at Ashby: what its servers answer, and a page that behaves as theirs does."""

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import BrowserContext, Request, Route
from pydantic import JsonValue, TypeAdapter

from applywell.schemas.job_boards import JobBoardAddress
from applywell.schemas.place_names import folded_place_name

ACME = JobBoardAddress(platform="ashby", name="acme")
JOB_ID = "2f6c1f6e-1111-4222-8333-944455556666"
ADDRESS = f"https://jobs.ashbyhq.com/acme/{JOB_ID}/application"
_FORM_ID = "6d0f7a52-1111-4222-8333-944455556666"
_API = "/api/non-user-graphql"
_UPLOADS = "https://uploads.example.com/"
_SCRIPT = (Path(__file__).parent / "page.js").read_text("utf-8")
_PLACES = (
    "Austin, Texas, United States",
    "Austin, Minnesota, United States",
    "Hyderabad, Telangana, India",
    "Hyderabad, Sindh, Pakistan",
    "India",
    "Indiana, United States",
    "Kolkata, West Bengal, India",
)
type Json = dict[str, JsonValue]
_JSON: TypeAdapter[Json] = TypeAdapter(Json)


def entry(
    path: str,
    title: str,
    kind: str,
    *,
    required: bool = False,
    more: Json | None = None,
) -> Json:
    """One question, as the form lists it."""
    field: Json = {"path": path, "title": title, "type": kind, "isDeactivated": False}
    return {
        "id": f"{_FORM_ID}_{path}",
        "field": field | (more or {}),
        "isRequired": required,
        "descriptionHtml": None,
        "isHidden": None,
    }


def options(*labels: str) -> Json:
    return {"selectableValues": [{"label": label, "value": label} for label in labels]}


def section(
    *entries: JsonValue, title: str | None = None, about: str | None = None, hidden: bool = False
) -> Json:
    return {
        "title": title,
        "descriptionHtml": about,
        "isHidden": hidden,
        "fieldEntries": list(entries),
    }


STANDARD: Sequence[Json] = (
    entry("_systemfield_name", "Full Name", "String", required=True),
    entry("_systemfield_email", "Email", "Email", required=True),
    entry("7a10", "Phone", "Phone"),
    entry(
        "_systemfield_location",
        "Location",
        "Location",
        more={"locationTypes": ["Country", "Region", "City"]},
    ),
    entry("_systemfield_resume", "Resume", "File", required=True),
)


def answer(*sections: Json, surveys: Sequence[Json] = (), more: Json | None = None) -> Json:
    posting: Json = {
        "applicationForm": {"id": _FORM_ID, "sections": [section(*STANDARD), *sections]},
        "surveyForms": [{"id": "survey", "sections": list(surveys)}] if surveys else [],
        "applicationLimitCalloutHtml": None,
        "automatedProcessingLegalNotice": None,
        "shouldAskForTextingConsent": False,
        "shouldAskForWhatsAppConsent": False,
        "legalEntityNameForTextingConsent": "Acme Inc.",
    }
    return {"data": {"jobPosting": posting | (more or {})}}


ACCEPTED: Json = {"__typename": "FormSubmitSuccess"}


def refused(*errors: Json) -> Json:
    """The form as it comes back, with what is wrong with it."""
    return {
        "__typename": "FormRender",
        "formErrors": list(errors),
        "sections": [section(*STANDARD)],
    }


def wrong(path: str) -> Json:
    return {"message": "This is not right", "fieldEntryId": f"{_FORM_ID}_{path}"}


def submitted(
    application: Json, *, surveys: Sequence[Json] | None = None, blocked: str | None = None
) -> Json:
    """What the page is told about an application, which names it otherwise beside surveys."""
    told: Json = {
        "applicationFormResult": application,
        "messages": {"blockMessageForCandidateHtml": blocked},
    }
    if surveys is None:
        return {"data": {"submitApplicationFormAction": told}}
    told["surveyFormResults"] = list(surveys)
    return {"data": {"submitMultipleFormsAction": told}}


def failed(kind: str | None = None) -> Json:
    details: Json = {"ashbyErrorType": kind} if kind else {}
    return {"data": None, "errors": [{"message": "It failed", "extensions": details}]}


class PracticeAshby:
    """Answers for the servers of Ashby. No request leaves the browser."""

    def __init__(self, form: Json | None = None) -> None:
        self.form = answer() if form is None else form
        self.behaves: Json = {
            "captcha": "passes",
            "times": 1,
            "forgetsChoices": False,
            "locksWhileSaving": False,
            "hidesNotices": None,
        }
        self.saved: Json = {}
        self.cannot_save: set[str] = set()
        self.save_seconds = 0.0
        self.uploads: list[bytes] = []
        self.operations: list[str] = []
        self.applications: list[str] = []
        self.says: Json | None = submitted(ACCEPTED)
        self.status = 200
        self.answers = True

    async def serve(self, context: BrowserContext) -> None:
        await context.route("**/*", self._answer)

    async def _answer(self, route: Route) -> None:
        request = route.request
        address = urlsplit(request.url)
        if request.url == ADDRESS:
            await route.fulfill(content_type="text/html; charset=utf-8", body=self._page())
        elif request.url.startswith(_UPLOADS):
            self.uploads.append(request.post_data_buffer or b"")
            await route.fulfill(status=204, headers={"access-control-allow-origin": "*"})
        elif address.path == _API:
            await self._operate(route, parse_qs(address.query)["op"][0])
        elif address.path == "/recaptcha/enterprise/bframe":
            await route.fulfill(content_type="text/html", body="<p>Which of these is a tree?</p>")
        else:
            await route.abort()

    async def _operate(self, route: Route, operation: str) -> None:
        self.operations.append(operation)
        asked = _variables(route.request)
        match operation:
            case "ApiOrganizationFromHostedJobsPageName":
                await route.fulfill(json={"data": {"organization": {"name": "Acme"}}})
            case "ApiJobPosting":
                await route.fulfill(json=self.form)
            case "ApiAutocompleteGeoLocation":
                await route.fulfill(json=_places(str(asked["text"])))
            case "ApiCreateFileUploadHandle":
                handle: Json = {"url": _UPLOADS, "handle": "a-handle"}
                await route.fulfill(json={"data": {"fileUploadHandle": handle}})
            case "ApiSetFormValue" | "ApiSetFormValueToFile":
                value = asked.get("value", asked.get("fileHandle"))
                await self._save(route, str(asked["path"]), value)
            case "ApiSubmitCandidateTextingConsent":
                await self._save(route, "smsConsent", asked["consent"])
            case "ApiSubmitCandidateWhatsAppConsent":
                await self._save(route, "whatsAppConsent", asked["consent"])
            case "ApiSubmitSingleApplicationFormAction" | "ApiSubmitMultipleFormsAction":
                await self._take(route, operation)
            case _:
                await route.abort()

    async def _save(self, route: Route, name: str, value: JsonValue) -> None:
        await asyncio.sleep(self.save_seconds)
        if name in self.cannot_save:
            await route.fulfill(json=failed())
            return
        self.saved[name] = value
        await route.fulfill(json={"data": {"setFormValue": {"id": _FORM_ID}}})

    async def _take(self, route: Route, operation: str) -> None:
        """Without an answer, the connection breaks after the application has arrived."""
        self.applications.append(operation)
        if not self.answers:
            await route.abort()
        elif self.says is None:
            await route.fulfill(status=self.status, body="<h1>It failed</h1>")
        else:
            await route.fulfill(status=self.status, json=self.says)

    def _page(self) -> str:
        return f"""<!doctype html>
<html lang="en">
  <head><meta charset="utf-8"><title>Practice application</title>
  <style>
    .hidden {{ display: none; }}
    .unseen {{ position: absolute; width: 1px; height: 1px; overflow: hidden; }}
    .calendar {{ position: absolute; width: 100%; height: 100%; }}
    label {{ text-transform: uppercase; }}
  </style></head>
  <body>
    <script>const PAGE = {json.dumps(self.behaves | {"jobId": JOB_ID})};</script>
    <script>{_SCRIPT}</script>
  </body>
</html>"""


def _variables(request: Request) -> Json:
    return _JSON.validate_python(_JSON.validate_json(request.post_data or "{}")["variables"])


def _places(text: str) -> Json:
    wanted = folded_place_name(text)
    found: list[JsonValue] = [
        {"name": name} for name in _PLACES if wanted and wanted in folded_place_name(name)
    ]
    return {"data": {"result": {"suggestions": found}}}
