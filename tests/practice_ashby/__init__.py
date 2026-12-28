"""What the servers of Ashby answer about an invented job, for tests to read."""

from collections.abc import Sequence

from pydantic import JsonValue

from applywell.schemas.job_boards import JobBoardAddress

ACME = JobBoardAddress(platform="ashby", name="acme")
JOB_ID = "2f6c1f6e-1111-4222-8333-944455556666"
_FORM_ID = "6d0f7a52-1111-4222-8333-944455556666"
type Json = dict[str, JsonValue]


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
