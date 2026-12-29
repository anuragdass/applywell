import re

import pytest
from playwright.async_api import Browser, Page, expect

from tests.web.conftest import EMAIL, PASSWORD, RunningApp
from tests.web.test_check_browser import SMALL_TARGETS, open_signed_in, tab_to
from tests.web.test_fields_browser import SIDEWAYS
from tests.web.test_resume_browser import press
from tests.web.test_settings import NEW_PASSWORD, WRONG_PASSWORD


async def fill_passwords(page: Page, current: str, new: str) -> None:
    await page.get_by_label("Current password", exact=True).fill(current)
    await page.get_by_label("New password", exact=True).fill(new)


async def test_a_password_is_changed_with_the_keyboard_and_other_devices_must_sign_in(
    chromium: Browser, app: RunningApp
) -> None:
    await app.complete_setup()
    elsewhere = await open_signed_in(chromium, app, "/")
    page = await open_signed_in(chromium, app, "/settings/password")
    await tab_to(page, page.get_by_label("Current password", exact=True))
    await page.keyboard.type(PASSWORD)
    await tab_to(page, page.get_by_label("New password", exact=True))
    await page.keyboard.type(NEW_PASSWORD)
    await page.keyboard.press("Enter")

    done = page.locator(".notice", has_text="Your password is changed.")
    await expect(done).to_be_in_viewport()
    await expect(elsewhere).to_have_url(f"{app.url}/login?expired=1")
    await page.close()
    await elsewhere.close()


@pytest.mark.parametrize("scripts", [True, False])
async def test_a_wrong_password_is_told_where_it_was_typed(
    chromium: Browser, app: RunningApp, scripts: bool
) -> None:
    await app.complete_setup()
    page = await open_signed_in(chromium, app, "/settings/password", scripts=scripts)
    await fill_passwords(page, WRONG_PASSWORD, NEW_PASSWORD)
    await press(page, "Change password")

    current = page.get_by_label("Current password", exact=True)
    await expect(current).to_be_focused()
    await expect(current).to_be_in_viewport()
    await expect(page.get_by_text("That is not your current password. Try again.")).to_be_visible()
    await page.close()


async def test_each_password_is_shown_by_itself(chromium: Browser, app: RunningApp) -> None:
    await app.complete_setup()
    page = await open_signed_in(chromium, app, "/settings/password")
    await fill_passwords(page, PASSWORD, NEW_PASSWORD)

    await page.get_by_role("button", name="Show new password").click()

    await expect(page.get_by_role("button", name="Hide new password")).to_be_visible()
    await expect(page.locator("#new_password")).to_have_attribute("type", "text")
    await expect(page.locator("#current_password")).to_have_attribute("type", "password")
    await expect(page.locator("input[name=username]")).to_have_value(EMAIL)
    await page.close()


async def test_signing_out_elsewhere_leaves_this_page_signed_in(
    chromium: Browser, app: RunningApp
) -> None:
    await app.complete_setup()
    elsewhere = await open_signed_in(chromium, app, "/")
    page = await open_signed_in(chromium, app, "/settings/sign-out-elsewhere")

    await press(page, "Sign out everywhere else")

    await expect(page.get_by_text("You are signed out everywhere else.")).to_be_visible()
    await expect(elsewhere).to_have_url(f"{app.url}/login?expired=1")
    await page.close()
    await elsewhere.close()


async def test_the_settings_fit_every_width_also_with_text_twice_as_large(
    chromium: Browser, app: RunningApp
) -> None:
    await app.complete_setup()
    page = await open_signed_in(chromium, app, "/settings")
    for path in ("", "/password", "/alerts", "/sign-out-elsewhere"):
        await page.goto(f"{app.url}/settings{path}")
        if path == "/password":
            await press(page, "Change password")
        for text_size in ("100%", "200%"):
            for width in (320, 768, 1440):
                await page.set_viewport_size({"width": width, "height": 900})
                await page.evaluate(
                    "size => document.documentElement.style.fontSize = size", text_size
                )
                assert await page.evaluate(SIDEWAYS) == 0, (path, text_size, width)
                assert await page.evaluate(SMALL_TARGETS) == [], (path, text_size, width)
    await page.close()


async def test_a_phone_signs_out_at_the_foot_of_the_settings(
    chromium: Browser, app: RunningApp
) -> None:
    await app.complete_setup()
    page = await open_signed_in(chromium, app, "/settings")
    buttons = page.get_by_role("button", name="Sign out", exact=True)
    await page.set_viewport_size({"width": 1440, "height": 900})
    await expect(buttons).to_have_count(1)
    assert await buttons.evaluate("button => button.closest('.sidebar') !== null")

    await page.set_viewport_size({"width": 320, "height": 700})
    await expect(buttons).to_have_count(1)
    assert await buttons.evaluate("button => button.closest('.sidebar') === null")
    await press(page, "Sign out")

    await expect(page).to_have_url(re.compile("/login"))
    await page.close()
