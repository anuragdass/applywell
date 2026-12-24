from pathlib import Path

from applywell.web.templating import STATIC_DIRECTORY
from tests.web.conftest import RunningApp
from tests.web.markup import elements

README_LOGO = Path(__file__).parents[2] / "docs" / "logo.svg"
LOGO_URL = "/static/logo.svg"


def test_the_readme_shows_the_logo_the_app_serves() -> None:
    assert README_LOGO.read_bytes() == (STATIC_DIRECTORY / "logo.svg").read_bytes()


async def test_a_signed_out_visitor_gets_the_logo_as_tab_icon_and_decoration(
    app: RunningApp,
) -> None:
    await app.create_account()
    async with app.client() as client:
        page = elements((await client.get("/login")).text)
        logo = await client.get(LOGO_URL)

    [icon] = [item for item in page if item.attributes.get("rel") == "icon"]
    [image] = [item for item in page if item.tag == "img"]
    assert icon.attributes["href"] == image.attributes["src"] == LOGO_URL
    assert image.attributes["alt"] == ""
    assert logo.status_code == 200
    assert logo.headers["content-type"].startswith("image/svg+xml")
