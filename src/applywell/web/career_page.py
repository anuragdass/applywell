"""The page with one form for work or study, to correct a fact or to add one."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from pydantic import TypeAdapter, ValidationError
from starlette.responses import Response

from applywell.schemas.career import CareerForm
from applywell.web.career_form import STILL_THERE, NameBox
from applywell.web.check_view import Item
from applywell.web.check_wording import DEGREE_LEVELS, LINK_KIND_CHOICES, MONTH_NAMES
from applywell.web.templating import templates

CHECK_PATH: Final = "/profile/check"
ADD_PATH: Final = CHECK_PATH + "/add/{kind}"
CAREER_FORM: Final[TypeAdapter[CareerForm]] = TypeAdapter(CareerForm)


def validated_form(typed: Mapping[str, object]) -> CareerForm:
    # FastAPI's own form models cannot be one of several, which the kind decides here.
    try:
        return CAREER_FORM.validate_python(typed)
    except ValidationError as refused:
        raise RequestValidationError(refused.errors()) from None


@dataclass(frozen=True)
class CareerPage:
    form: CareerForm
    heading: str
    reason: str
    action: str
    back_path: str
    box: NameBox | None = None
    since: UUID | None = None
    entry: Item | None = None
    """What is changed, with where it comes from."""


@dataclass(frozen=True)
class Existing:
    """The entry that a refused form repeats."""

    path: str
    words: str


def career_page(
    request: Request,
    page: CareerPage,
    *,
    errors: dict[str, tuple[str, ...]] | None = None,
    existing: Existing | None = None,
    gone_words: str | None = None,
) -> Response:
    return templates.TemplateResponse(
        request,
        "check_form.html",
        {
            "page": page,
            "form": page.form,
            "errors": errors or {},
            "existing": existing,
            "gone_words": gone_words,
            "months": MONTH_NAMES,
            "link_kinds": LINK_KIND_CHOICES,
            "degree_levels": DEGREE_LEVELS,
            "still_there": STILL_THERE,
            "check_path": CHECK_PATH,
        },
        status_code=409 if gone_words else 422 if errors else 200,
    )
