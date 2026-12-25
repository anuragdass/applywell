import pytest
from playwright.async_api import BrowserContext, Page, async_playwright, expect

from applywell.web.design_tokens import READABLE_TEXT, VISIBLE_EDGE
from tests.web.conftest import EMAIL, RunningApp
from tests.web.test_browser import (
    MEASURE_CONTRAST,
    fill_access_form,
    fill_basics,
    password_field,
)

TEXT_CONTRAST = f"""() => {{{MEASURE_CONTRAST}
  const words = "label, legend, p, .control__input, .choice__text, .field__optional, .button, a";
  return [...document.querySelectorAll("#fields :is(" + words + ")")].map((item) => [
    item.className + " " + item.id + " " + item.textContent.trim().slice(0, 40),
    contrast(ground(item), getComputedStyle(item).color),
  ]);
}}"""
EDGE_CONTRAST = f"""() => {{{MEASURE_CONTRAST}
  const boxes = ".control:not(:has([readonly], :disabled)), .choice__input:not(:disabled)";
  return [...document.querySelectorAll("#fields :is(" + boxes + ")")].flatMap((item) => {{
    const edge = getComputedStyle(item).borderTopColor;
    return [item, item.parentElement].map((side) => [
      item.className + " " + (item.id || item.querySelector("[id]").id),
      item.matches(":checked") && side === item ? 21 : contrast(ground(side), edge),
    ]);
  }});
}}"""
SIDEWAYS = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
STICKING_OUT = """() => {
  const edge = document.querySelector(".panel").getBoundingClientRect().right;
  return [...document.querySelectorAll(".panel *")]
    .filter((item) => item.getBoundingClientRect().right > edge)
    .map((item) => item.className + " " + item.textContent.trim());
}"""
TWICE_AS_LARGE = 'document.styleSheets[0].insertRule("html { font-size: 200% }")'
FRAME = """item => {
  const style = getComputedStyle(item.closest(".control, .choice"));
  return [style.backgroundColor, style.borderColor, style.outlineStyle, style.outlineColor];
}"""


async def send_empty(page: Page, button: str) -> None:
    await page.evaluate("document.querySelectorAll('form').forEach((form) => form.noValidate = 1)")
    await page.get_by_role("button", name=button, exact=True).click()
    await expect(page.locator("#error-summary")).to_be_focused()


async def open_basics(page: Page, app: RunningApp) -> None:
    await page.goto(f"{app.url}/signup")
    await fill_access_form(page)
    await page.get_by_role("button", name="Create account").click()
    await expect(page).to_have_url(f"{app.url}/setup/basics")


async def test_fields_are_readable_and_their_edges_visible_on_every_ground(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await page.goto(f"{quiet_app.url}/gallery")

    words: list[tuple[str, float]] = await page.evaluate(TEXT_CONTRAST)
    edges: list[tuple[str, float]] = await page.evaluate(EDGE_CONTRAST)

    assert len(words) > 300
    assert len(edges) > 200
    assert [item for item in words if item[1] < READABLE_TEXT] == []
    assert [item for item in edges if item[1] < VISIBLE_EDGE] == []


async def test_fields_are_big_enough_to_touch_and_do_not_make_a_phone_zoom(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await page.set_viewport_size({"width": 320, "height": 800})
    await page.goto(f"{quiet_app.url}/gallery")

    heights: list[float] = await page.locator(
        "#fields :is(.control, .choice, .control .button)"
    ).evaluate_all("items => items.filter((i) => i.offsetWidth).map((item) => item.offsetHeight)")
    sizes: list[float] = await page.locator("#fields .control__input").evaluate_all(
        "items => items.map((item) => parseFloat(getComputedStyle(item).fontSize))"
    )

    assert min(heights) >= 44
    assert min(sizes) >= 16


@pytest.mark.parametrize("ground", ["page", "on-attention"])
async def test_the_gallery_shows_the_field_states_a_pointer_and_the_keyboard_cause(
    browser: BrowserContext, quiet_app: RunningApp, ground: str
) -> None:
    page = await browser.new_page()
    await page.emulate_media(reduced_motion="reduce")
    await page.goto(f"{quiet_app.url}/gallery")

    for real, hovered, focused in (
        ("filled", "hover", "focus"),
        ("list-long", "list-hover", "list-focus"),
        ("visa", "place-hover", "places-focus"),
    ):
        control = page.locator(f"#light-{ground}-{real}")
        rest = await control.evaluate(FRAME)
        await control.hover()
        shown = await page.locator(f"#light-{ground}-{hovered}").evaluate(FRAME)
        assert await control.evaluate(FRAME) == shown != rest
        await page.mouse.move(0, 0)
        await control.focus()
        shown = await page.locator(f"#light-{ground}-{focused}").evaluate(FRAME)
        assert await control.evaluate(FRAME) == shown != rest


async def test_the_links_to_mistakes_are_big_enough_to_touch(quiet_app: RunningApp) -> None:
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        context = await chromium.new_context(has_touch=True, is_mobile=True)
        page = await context.new_page()
        await page.goto(f"{quiet_app.url}/gallery")

        heights: list[float] = await page.locator("#light-summary a").evaluate_all(
            "links => links.map((link) => link.getBoundingClientRect().height)"
        )

        assert len(heights) == 3
        assert min(heights) >= 44
        await chromium.close()


async def test_yes_and_no_share_a_line_only_where_both_fit(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await page.goto(f"{quiet_app.url}/gallery")
    question = page.locator(".choices", has=page.locator("#light-page-visa"))
    choices = question.locator(".choice")

    async def tops() -> list[float]:
        found: list[float] = await choices.evaluate_all(
            "items => items.map((item) => item.offsetTop)"
        )
        return found

    yes, no = await tops()
    assert yes == no

    await page.set_viewport_size({"width": 320, "height": 640})
    await page.evaluate(TWICE_AS_LARGE)
    yes, no = await tops()
    assert yes < no


@pytest.mark.parametrize("width", [320, 360])
async def test_the_forms_fit_a_phone_with_text_twice_as_large(
    browser: BrowserContext, quiet_app: RunningApp, width: int
) -> None:
    await browser.add_init_script(
        f'document.addEventListener("DOMContentLoaded", () => {{ {TWICE_AS_LARGE} }})'
    )
    page = await browser.new_page()
    await page.set_viewport_size({"width": width, "height": 640})

    async def assert_it_fits() -> None:
        assert await page.evaluate(SIDEWAYS) == 0
        assert await page.evaluate(STICKING_OUT) == []

    await page.goto(f"{quiet_app.url}/signup")
    await assert_it_fits()
    await send_empty(page, "Create account")
    await assert_it_fits()
    await open_basics(page, quiet_app)
    await assert_it_fits()
    await send_empty(page, "Save and continue")
    await assert_it_fits()
    await browser.clear_cookies()
    await page.goto(f"{quiet_app.url}/login")
    await assert_it_fits()
    await send_empty(page, "Sign in")
    await assert_it_fits()


async def test_an_error_goes_when_the_person_leaves_a_field_they_changed(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await open_basics(page, quiet_app)
    await send_empty(page, "Save and continue")
    name = page.get_by_label("Full name")
    summary = page.locator("#error-summary")

    await name.press("Tab")
    await expect(page.locator("#full_name-error")).to_be_visible()
    await name.press_sequentially("Asha")
    await expect(page.locator("#full_name-error")).to_be_visible()
    await name.press("Tab")

    await expect(page.locator("#full_name-error")).to_have_count(0)
    await expect(name).not_to_have_attribute("aria-invalid", "true")
    await expect(name).not_to_have_attribute("aria-describedby", "full_name-error")
    assert "(changed)" in await summary.locator(".summary__changed").aria_snapshot()
    assert (await summary.aria_snapshot()).count("(changed)") == 1
    await expect(summary).to_have_accessible_name("5 things left to correct")

    await page.get_by_label("Country you live in").select_option("IN")
    await expect(page.locator("#country-error, #phone_code-error")).to_have_count(0)
    await page.get_by_label("India", exact=True).check()
    await expect(page.locator("#markets-error")).to_have_count(0)
    group = page.get_by_role("group", name="look for jobs?")
    await expect(group).to_have_attribute("aria-describedby", "markets-hint")
    await expect(page.locator("#city-error, #phone-error")).to_have_count(2)
    await expect(summary).to_have_class("notice notice--danger summary")

    await page.get_by_label("City you live in").fill("Pune")
    await page.get_by_label("Phone number").fill("12345")
    await expect(summary).to_have_accessible_name("1 thing left to correct")
    await page.get_by_label("Phone number").press("Tab")
    await expect(summary).to_have_class("notice summary")
    await expect(summary).to_have_accessible_name(
        "Choose “Save and continue” to check your changes"
    )
    await expect(summary).to_have_accessible_description("Nothing from this page has been saved.")


async def test_an_error_about_two_fields_goes_when_either_is_changed(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await open_basics(page, quiet_app)
    await fill_basics(page)
    code = page.get_by_label("Country code")
    await code.select_option("US")
    save = page.get_by_role("button", name="Save and continue")
    await save.click()
    await expect(page.locator("#phone-error")).to_contain_text("United States (+1)")

    await code.select_option("IN")

    await expect(page.locator("#phone-error")).to_have_count(0)
    await expect(page.get_by_label("Phone number")).not_to_have_attribute("aria-invalid", "true")
    await expect(page.locator("#error-summary")).to_have_class("notice summary")
    await save.click()
    await expect(page).to_have_url(f"{quiet_app.url}/setup/work-eligibility")


async def test_an_error_about_two_fields_goes_when_the_code_follows_the_country(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await open_basics(page, quiet_app)
    await page.get_by_label("Phone number").fill("call me")
    await page.get_by_role("button", name="Save and continue").click()
    await expect(page.locator("#phone-error, #phone_code-error")).to_have_count(2)

    await page.get_by_label("Country you live in").select_option("IN")

    await expect(page.get_by_label("Country code")).to_have_value("IN")
    await expect(page.locator("#phone-error, #phone_code-error")).to_have_count(0)


async def test_a_new_code_does_not_fill_in_a_missing_number(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await open_basics(page, quiet_app)
    await send_empty(page, "Save and continue")

    await page.get_by_label("Country code").select_option("IN")

    await expect(page.locator("#phone_code-error")).to_have_count(0)
    await expect(page.locator("#phone-error")).to_have_text("Enter your phone number.")
    await expect(page.locator("#error-summary")).to_have_accessible_name("5 things left to correct")


async def test_a_long_error_leaves_each_label_beside_its_control(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await open_basics(page, quiet_app)
    await fill_basics(page)
    await page.get_by_label("Phone number").fill("12345")
    await page.get_by_role("button", name="Save and continue").click()
    await expect(page.locator("#phone-error")).to_be_visible()

    label = await page.locator("label[for=phone_code]").bounding_box()
    code = await page.get_by_label("Country code").bounding_box()
    number = await page.get_by_label("Phone number").bounding_box()

    assert label
    assert code
    assert number
    assert code["y"] - (label["y"] + label["height"]) < 16
    assert abs(code["y"] + code["height"] - number["y"] - number["height"]) <= 1


async def test_taking_an_error_away_does_not_move_the_button_being_pressed(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    await quiet_app.create_account()
    page = await browser.new_page()
    await page.goto(f"{quiet_app.url}/login")
    await fill_access_form(page, "not the password")
    await page.keyboard.press("Enter")
    await expect(page.locator("#password-error")).to_be_visible()

    await fill_access_form(page)
    box = await page.get_by_role("button", name="Sign in").bounding_box()
    assert box
    await page.mouse.move(box["x"] + 20, box["y"] + box["height"] - 3)
    await page.mouse.down()
    await expect(page.locator("#password-error")).to_be_visible()
    await page.mouse.up()

    await expect(page).to_have_url(f"{quiet_app.url}/setup/basics")


@pytest.mark.parametrize(
    "ending",
    [
        "document.body.dispatchEvent(new DragEvent('dragend', { bubbles: true }))",
        "document.body.dispatchEvent(new PointerEvent('pointercancel', { bubbles: true }))",
        "window.dispatchEvent(new FocusEvent('blur'))",
    ],
)
async def test_a_press_that_ends_without_a_release_does_not_keep_an_old_error(
    browser: BrowserContext, quiet_app: RunningApp, ending: str
) -> None:
    await quiet_app.create_account()
    page = await browser.new_page()
    await page.goto(f"{quiet_app.url}/login")
    await fill_access_form(page, "not the password")
    await page.keyboard.press("Enter")
    error = page.locator("#password-error")
    await expect(error).to_be_visible()

    await page.locator("h1").hover()
    await page.mouse.down()
    await page.get_by_label("Password", exact=True).fill("another password")
    await page.get_by_label("Password", exact=True).dispatch_event("change")
    await expect(error).to_be_visible()
    await page.evaluate(ending)

    await expect(error).to_have_count(0)


@pytest.mark.parametrize("scripts", [True, False])
async def test_the_summary_takes_a_person_to_each_field(
    browser: BrowserContext, quiet_app: RunningApp, scripts: bool
) -> None:
    page = await browser.new_page()
    await page.set_viewport_size({"width": 320, "height": 480})
    await open_basics(page, quiet_app)
    if not scripts:
        await page.route("**/*.js", lambda route: route.abort())
        await page.reload()
    await page.get_by_role("button", name="Save and continue").click()
    await expect(page.get_by_role("group", name="6 things to correct")).to_be_focused()
    await expect(page.get_by_role("alert").filter(has_text="correct")).to_have_count(0)

    for words, field in (
        ("Enter your full name.", "full_name"),
        ("Choose the country code of your phone number.", "phone_code"),
        ("Choose at least one place to look for jobs.", "markets"),
    ):
        await page.get_by_role("link", name=words).press("Enter")
        await expect(page.locator(f"#{field}")).to_be_focused()
        await expect(page.locator(f"#{field}-error")).to_be_in_viewport()
        if scripts:
            await expect(page.locator(f"label[for={field}], #{field}-legend")).to_be_in_viewport(
                ratio=1
            )
            assert page.url == f"{quiet_app.url}/setup/basics"


async def test_a_short_form_with_one_mistake_leads_straight_to_the_field(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await page.goto(f"{quiet_app.url}/signup")
    await fill_access_form(page, "short")
    await page.keyboard.press("Enter")

    await expect(password_field(page)).to_be_focused()
    await expect(page.locator("#error-summary")).to_have_count(0)
    await expect(password_field(page)).to_have_accessible_description(
        "At least 12 characters. A few unrelated words work well. Use at least 12 characters."
    )
    await expect(page.get_by_label("Email address")).to_have_value(EMAIL)


async def test_a_shown_password_is_sent_from_a_password_field(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await page.goto(f"{quiet_app.url}/signup")
    await fill_access_form(page)
    await page.get_by_role("button", name="Show password").click()
    await expect(password_field(page)).to_have_attribute("type", "text")
    await page.evaluate(
        """document.addEventListener("submit", (event) => {
          event.preventDefault();
          window.sentFrom = document.getElementById("password").type;
        })"""
    )
    await page.keyboard.press("Tab")
    await page.keyboard.press("Enter")

    assert await page.evaluate("window.sentFrom") == "password"
    await expect(page.get_by_role("button", name="Show password")).to_be_visible()


async def test_forced_colours_keep_choices_and_errors_apart(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await page.emulate_media(forced_colors="active")
    await page.goto(f"{quiet_app.url}/gallery")
    width = "item => getComputedStyle(item.closest('.control, .choice')).borderTopWidth"

    await expect(page.locator("#light-page-places")).to_have_css("appearance", "auto")
    assert await page.locator("#light-page-wrong").evaluate(width) == "2px"
    assert await page.locator("#light-page-filled").evaluate(width) == "1px"
    assert await page.locator("#light-page-places").evaluate(width) == "2px"
