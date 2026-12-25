from pathlib import PurePosixPath

from fastapi import APIRouter, Request
from starlette.responses import Response

from applywell.web.design_tokens import (
    GROUNDS,
    READABLE_TEXT,
    VISIBLE_EDGE,
    measure_contrast,
    read_colours,
    read_tokens,
)
from applywell.web.middleware.access import GALLERY_PATH
from applywell.web.templating import environment, templates

GALLERY_SECTIONS = {
    "colour": "Colour",
    "type": "Type",
    "spacing": "Spacing",
    "corners": "Corners and borders",
    "shadows": "Shadows",
    "icons": "Icons",
    "buttons": "Buttons and links",
    "fields": "Form fields",
    "focus": "Focus",
    "motion": "Motion",
}

router = APIRouter()


def icon_names() -> list[str]:
    return [PurePosixPath(name).stem for name in environment.list_templates(extensions=["svg"])]


@router.get(GALLERY_PATH)
async def show_gallery(request: Request) -> Response:
    colours = read_colours()
    return templates.TemplateResponse(
        request,
        "gallery/index.html",
        {
            "sections": GALLERY_SECTIONS,
            "tokens": read_tokens(),
            "colours": colours,
            "grounds": GROUNDS,
            "contrast": measure_contrast(colours),
            "readable_text": READABLE_TEXT,
            "visible_edge": VISIBLE_EDGE,
            "icon_names": icon_names(),
        },
    )
