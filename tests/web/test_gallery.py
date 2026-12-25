import pytest

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.web.design_tokens import GROUNDS, read_tokens
from applywell.web.middleware.headers import CONTENT_SECURITY_POLICY
from applywell.web.routes.gallery import GALLERY_SECTIONS
from applywell.web.templating import STATIC_DIRECTORY
from tests.web.conftest import RunningApp, running_app
from tests.web.markup import elements


async def test_local_mode_shows_the_gallery_without_signing_in(app: RunningApp) -> None:
    async with app.client() as client:
        response = await client.get("/gallery")

    identifiers = {item.attributes.get("id") for item in elements(response.text)}
    assert response.status_code == 200
    assert identifiers >= GALLERY_SECTIONS.keys()
    assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY
    assert "style=" not in response.text
    assert "<style" not in response.text
    assert "<script" not in response.text


@pytest.mark.parametrize("path", ["/gallery/", "/gallery/x", "/gallery-x", "/gallery.html"])
async def test_only_the_gallery_itself_opens_without_signing_in(app: RunningApp, path: str) -> None:
    await app.create_account()
    async with app.client() as client:
        response = await client.get(path)

    assert (response.status_code, response.headers["location"]) == (303, "/login")


async def test_production_has_no_gallery(production_settings: Settings, database: Database) -> None:
    async with running_app(production_settings) as app, app.client() as client:
        signed_in = await app.new_session()
        session = {"Cookie": f"applywell_session={signed_in.token.get_secret_value()}"}
        visitor = await client.get("/gallery")
        member = await client.get("/gallery", headers=session)

    assert (visitor.status_code, visitor.headers["location"]) == (303, "/login")
    assert member.status_code == 404
    assert "Page not found" in member.text


def test_the_gallery_paints_every_colour_it_names() -> None:
    styles = (STATIC_DIRECTORY / "css" / "gallery.css").read_text()

    for ground in GROUNDS:
        assert f"  background: var(--color-{ground.token});" in styles
        for ink in ground.inks:
            assert f"  color: var(--color-{ink});" in styles


async def test_an_icon_is_hidden_or_named(app: RunningApp) -> None:
    async with app.client() as client:
        page = elements((await client.get("/gallery")).text)

    icons = [
        item.attributes
        for item in page
        if (item.attributes.get("class") or "").startswith("icon icon--")
    ]
    named = [icon for icon in icons if "aria-label" in icon]
    assert [(icon["role"], icon["aria-label"]) for icon in named] == [("img", "Problem")]
    assert all(icon.get("aria-hidden") == "true" for icon in icons if icon not in named)


@pytest.mark.parametrize(
    "foundation",
    [
        "text",
        "weight",
        "leading",
        "tracking",
        "space",
        "radius",
        "shadow",
        "icon",
        "focus",
        "duration",
        "ease",
        "layer",
        "breakpoint",
    ],
)
async def test_the_gallery_names_every_step_of_a_foundation(
    app: RunningApp, foundation: str
) -> None:
    async with app.client() as client:
        page = (await client.get("/gallery")).text

    steps = [name for name in read_tokens() if name.startswith(f"{foundation}-")]
    assert steps
    assert [name for name in steps if name not in page] == []
