import json
from collections.abc import AsyncGenerator

import pytest
from playwright.async_api import (
    BrowserContext,
    ConsoleMessage,
    Locator,
    Page,
    Worker,
    expect,
)

from applywell.services.push_alerts import TEST_ALERT
from tests.conftest import eventually
from tests.push_service import Browser, PushService
from tests.web.conftest import RunningApp, stop_the_clock
from tests.web.test_alerts import endpoints, fake_service
from tests.web.test_browser import open_dashboard

# A headless browser has no push service and grants no notifications, so both are stood in for.
STAND_IN = """(subscription) => {
  const note = (what) =>
    localStorage.setItem("calls", (localStorage.getItem("calls") ?? "") + what + " ");
  const kept = () => localStorage.getItem("subscribed") === "yes";
  const made = () => ({
    endpoint: subscription.endpoint,
    options: { applicationServerKey: Uint8Array.fromBase64(
      localStorage.getItem("key"), { alphabet: "base64url" }).buffer },
    toJSON: () => ({ endpoint: subscription.endpoint,
      keys: { p256dh: subscription.p256dh, auth: subscription.auth } }),
    unsubscribe: async () => {
      note("unsubscribed");
      if (localStorage.getItem("hang-off")) await new Promise(() => {});
      localStorage.removeItem("subscribed");
      return true;
    },
  });
  PushManager.prototype.getSubscription = async () => (kept() ? made() : null);
  PushManager.prototype.subscribe = async (options) => {
    note("subscribed");
    if (localStorage.getItem("hang")) await new Promise(() => {});
    if (localStorage.getItem("refuse")) throw new DOMException("no service", "AbortError");
    localStorage.setItem("subscribed", "yes");
    localStorage.setItem("key", options.applicationServerKey);
    return made();
  };
  Object.defineProperty(Notification, "permission",
    { get: () => localStorage.getItem("permission") ?? "default" });
  Notification.requestPermission = async () => {
    note("asked");
    const answer = localStorage.getItem("answer") ?? "granted";
    localStorage.setItem("permission", answer);
    return answer;
  };
}"""

SPY_ON_THE_WORKER = """() => {
  self.shown = [];
  self.opened = [];
  self.registration.showNotification = async (title, options) => {
    self.shown.push({ title, ...options });
  };
  self.clients.openWindow = async (address) => { self.opened.push(address); };
}"""


@pytest.fixture
async def service(app: RunningApp, monkeypatch: pytest.MonkeyPatch) -> PushService:
    return fake_service(app, monkeypatch)


@pytest.fixture
def this_browser() -> Browser:
    return Browser()


@pytest.fixture
async def page(
    browser: BrowserContext, app: RunningApp, this_browser: Browser
) -> AsyncGenerator[Page]:
    script = f"({STAND_IN})({this_browser.subscription.model_dump_json()})"
    await browser.add_init_script(script)
    page = await open_dashboard(browser, app)
    problems: list[str] = []
    page.on("pageerror", lambda error: problems.append(str(error)))

    def note(said: ConsoleMessage) -> None:
        if said.type == "error":
            problems.append(said.text)

    page.on("console", note)
    await page.get_by_role("link", name="Settings").click()
    await page.get_by_role("link", name="Alerts").click()
    yield page
    assert problems == []


def turn_on_button(page: Page) -> Locator:
    return page.get_by_role("button", name="Turn on alerts")


async def delivered_to(page: Page, app: RunningApp, data: str) -> Worker:
    worker = page.context.service_workers[0]
    await worker.evaluate(SPY_ON_THE_WORKER)
    session = await page.context.new_cdp_session(page)
    registrations: list[str] = []
    session.on(
        "ServiceWorker.workerRegistrationUpdated",
        lambda event: registrations.extend(
            found["registrationId"] for found in event["registrations"]
        ),
    )
    await session.send("ServiceWorker.enable")

    async def registered() -> bool:
        return bool(registrations)

    await eventually(registered)
    await session.send(
        "ServiceWorker.deliverPushMessage",
        {"origin": app.url, "registrationId": registrations[0], "data": data},
    )
    return worker


async def test_alerts_are_turned_on_tested_shown_opened_and_turned_off(
    page: Page, app: RunningApp, service: PushService, this_browser: Browser
) -> None:
    await turn_on_button(page).click()
    await expect(page.get_by_text("Alerts are on in this browser.")).to_be_visible()

    await page.get_by_role("button", name="Send a test alert").click()
    await expect(page.get_by_role("status").filter(has_text="Test alert sent")).to_be_visible()
    message = this_browser.read(service.received[0])
    worker = await delivered_to(page, app, message.model_dump_json())

    async def shown() -> bool:
        return bool(await worker.evaluate("self.shown.length"))

    await eventually(shown)
    assert await worker.evaluate("self.shown") == [
        {
            "title": TEST_ALERT.title,
            "body": TEST_ALERT.body,
            "tag": "test",
            "renotify": True,
            "data": {"path": "/settings/alerts"},
        }
    ]
    await page.goto(f"{app.url}/")
    await worker.evaluate(
        """() => self.dispatchEvent(Object.assign(new Event("notificationclick"), {
          notification: { close() {}, data: { path: "/settings" } }, waitUntil() {} }))"""
    )

    async def opened() -> bool:
        addresses: list[str] = await worker.evaluate("self.opened")
        return addresses == [f"{app.url}/settings"]

    await eventually(opened)

    await page.goto(f"{app.url}/settings/alerts")
    await page.get_by_role("button", name="Turn off in this browser").click()
    await expect(page.get_by_text("Alerts are now off in this browser.")).to_be_visible()
    await expect(turn_on_button(page)).to_be_visible()
    assert await endpoints(app.context.database) == []
    assert await page.evaluate("localStorage.getItem('subscribed')") is None


@pytest.mark.parametrize(
    "data",
    [
        "not json",
        json.dumps({"title": "t", "body": "b", "path": "/"}),
        json.dumps({"title": "t", "body": "b", "topic": "test", "path": "//evil.example/"}),
        json.dumps({"title": "t", "body": "b", "topic": "test", "path": "https://evil.example/"}),
        json.dumps({"title": 1, "body": "b", "topic": "test", "path": "/"}),
        json.dumps({"title": "t" * 81, "body": "b", "topic": "test", "path": "/"}),
        json.dumps({"title": "t", "body": "b" * 201, "topic": "test", "path": "/"}),
    ],
)
async def test_a_push_that_cannot_be_read_shows_only_fixed_words(
    page: Page, app: RunningApp, data: str
) -> None:
    await turn_on_button(page).click()
    await expect(page.get_by_text("Alerts are on in this browser.")).to_be_visible()

    worker = await delivered_to(page, app, data)

    async def shown() -> bool:
        return bool(await worker.evaluate("self.shown.length"))

    await eventually(shown)
    assert await worker.evaluate("self.shown") == [
        {
            "title": "Applywell",
            "body": "Open Applywell.",
            "tag": "unknown",
            "renotify": True,
            "data": {"path": "/"},
        }
    ]


async def the_worker(page: Page) -> Worker:
    await turn_on_button(page).click()
    await expect(page.get_by_text("Alerts are on in this browser.")).to_be_visible()
    worker = page.context.service_workers[0]
    await worker.evaluate(SPY_ON_THE_WORKER)
    return worker


PRESS = """path => self.dispatchEvent(Object.assign(new Event("notificationclick"), {
  notification: { close() {}, data: { path } }, waitUntil(work) { self.done = work; } }))"""


async def test_a_press_opens_no_address_outside_the_app(page: Page) -> None:
    worker = await the_worker(page)

    await worker.evaluate(PRESS, "https://evil.example/")
    await worker.evaluate("self.done")

    assert await worker.evaluate("self.opened") == []


async def test_a_press_shows_the_page_that_is_already_open(page: Page) -> None:
    worker = await the_worker(page)
    await worker.evaluate("""() => {
      self.focused = 0;
      self.clients.matchAll = async () => [
        { url: self.location.origin + "/settings", focus: async () => { self.focused += 1; } },
      ];
    }""")

    await worker.evaluate(PRESS, "/settings")
    await worker.evaluate("self.done")

    assert await worker.evaluate("[self.focused, self.opened.length]") == [1, 0]


async def test_a_subscription_the_browser_replaces_is_made_again(page: Page) -> None:
    worker = await the_worker(page)

    options = await worker.evaluate("""async () => {
      const asked = [];
      self.registration.pushManager.subscribe = async (options) => asked.push(options);
      let done;
      self.dispatchEvent(Object.assign(new Event("pushsubscriptionchange"), {
        oldSubscription: { options: { userVisibleOnly: true } },
        waitUntil(work) { done = work; } }));
      await done;
      return asked;
    }""")

    assert options == [{"userVisibleOnly": True}]


async def calls(page: Page) -> list[str]:
    made: str = await page.evaluate("localStorage.getItem('calls') ?? ''")
    return made.split()


async def test_permission_is_asked_only_after_the_press(page: Page) -> None:
    await expect(turn_on_button(page)).to_be_visible()
    assert await calls(page) == []

    await turn_on_button(page).click()

    await expect(page.get_by_text("Alerts are on in this browser.")).to_be_visible()
    assert (await calls(page))[0] == "asked"


async def test_a_subscription_left_in_the_browser_is_replaced(page: Page) -> None:
    await page.evaluate(
        "localStorage.setItem('subscribed', 'yes'); localStorage.setItem('key', 'AAAA')"
    )

    await turn_on_button(page).click()

    await expect(page.get_by_text("Alerts are on in this browser.")).to_be_visible()
    assert await calls(page) == ["asked", "unsubscribed", "subscribed"]


async def test_turning_on_is_given_up_after_a_minute(page: Page) -> None:
    await stop_the_clock(page)
    await page.reload()
    await page.evaluate("localStorage.setItem('hang', 'yes')")
    failed = page.get_by_text("Alerts could not be turned on")

    await turn_on_button(page).click()
    await eventually_called(page, "subscribed")
    await page.clock.run_for(59_000)
    await expect(failed).to_be_hidden()
    await page.clock.run_for(1_000)

    await expect(failed).to_be_visible()


async def eventually_called(page: Page, what: str) -> None:
    async def called() -> bool:
        return what in await calls(page)

    await eventually(called)


async def test_turning_off_does_not_wait_long_for_the_browser(page: Page, app: RunningApp) -> None:
    await turn_on_button(page).click()
    await expect(page.get_by_text("Alerts are on in this browser.")).to_be_visible()
    await stop_the_clock(page)
    await page.reload()
    await page.evaluate("localStorage.setItem('hang-off', 'yes'); localStorage.removeItem('calls')")

    await page.get_by_role("button", name="Turn off in this browser").click()
    await eventually_called(page, "unsubscribed")
    await page.clock.run_for(2_000)
    assert len(await endpoints(app.context.database)) == 1
    await page.clock.run_for(1_000)

    await expect(page.get_by_text("Alerts are now off in this browser.")).to_be_visible()
    assert await endpoints(app.context.database) == []


async def test_what_was_done_is_not_said_again_after_a_reload(page: Page, app: RunningApp) -> None:
    await turn_on_button(page).click()
    await page.get_by_role("button", name="Turn off in this browser").click()
    done = page.get_by_text("Alerts are now off in this browser.")
    await expect(done).to_be_visible()

    await page.reload()

    await expect(turn_on_button(page)).to_be_visible()
    await expect(done).to_be_hidden()


@pytest.mark.parametrize(
    ("answer", "words"),
    [
        ("denied", "Alerts are blocked in this browser"),
        ("default", "The browser was not allowed to show them"),
    ],
)
async def test_a_person_who_does_not_allow_alerts_is_told_where_they_stand(
    page: Page, app: RunningApp, answer: str, words: str
) -> None:
    await page.evaluate("answer => localStorage.setItem('answer', answer)", answer)

    await turn_on_button(page).click()

    await expect(page.get_by_text(words)).to_be_visible()
    assert await endpoints(app.context.database) == []


async def test_a_push_service_that_cannot_be_reached_can_be_tried_again(
    page: Page, app: RunningApp
) -> None:
    await page.evaluate("localStorage.setItem('refuse', 'yes')")
    await turn_on_button(page).click()
    await expect(page.get_by_text("Alerts could not be turned on")).to_be_visible()

    await page.evaluate("localStorage.removeItem('refuse')")
    await turn_on_button(page).click()

    await expect(page.get_by_text("Alerts are on in this browser.")).to_be_visible()


async def test_permission_taken_back_in_the_browser_shows_as_blocked(
    page: Page,
) -> None:
    await turn_on_button(page).click()
    await expect(page.get_by_text("Alerts are on in this browser.")).to_be_visible()

    await page.evaluate("localStorage.setItem('permission', 'denied')")
    await page.reload()

    await expect(page.get_by_text("Alerts are blocked in this browser")).to_be_visible()


async def test_a_subscription_the_browser_changed_is_followed_on_the_next_page(
    page: Page, app: RunningApp, browser: BrowserContext
) -> None:
    await turn_on_button(page).click()
    await expect(page.get_by_text("Alerts are on in this browser.")).to_be_visible()
    changed = Browser(endpoint="https://fcm.googleapis.com/fcm/send/changed-by-the-browser")
    await browser.add_init_script(f"({STAND_IN})({changed.subscription.model_dump_json()})")

    await page.goto(f"{app.url}/")

    async def followed() -> bool:
        return await endpoints(app.context.database) == [changed.endpoint]

    await eventually(followed)


@pytest.mark.parametrize(
    ("script", "words"),
    [
        ("delete window.PushManager", "This browser cannot show alerts"),
        (
            "Object.defineProperty(window, 'isSecureContext', { value: false })",
            "Alerts need a secure address",
        ),
        (
            "Object.defineProperty(navigator, 'userAgent', { get: () => 'iPhone' })",
            "Not on iPhone or iPad yet",
        ),
    ],
)
async def test_a_browser_that_cannot_have_alerts_is_told_why(
    browser: BrowserContext, app: RunningApp, script: str, words: str
) -> None:
    await browser.add_init_script(script)
    page = await open_dashboard(browser, app)

    await page.goto(f"{app.url}/settings/alerts")

    await expect(page.get_by_text(words)).to_be_visible()
    await expect(turn_on_button(page)).to_be_hidden()


async def test_without_javascript_the_page_says_what_alerts_need(
    browser: BrowserContext, app: RunningApp
) -> None:
    await open_dashboard(browser, app)
    assert browser.browser
    plain = await browser.browser.new_context(
        java_script_enabled=False, storage_state=await browser.storage_state()
    )
    page = await plain.new_page()

    await page.goto(f"{app.url}/settings/alerts")

    # Playwright's text search passes over <noscript>, so the notice is found by where it is.
    notice = page.locator("noscript .notice")
    await expect(notice).to_be_visible()
    await expect(notice).to_contain_text("Alerts need JavaScript")
    await expect(page.get_by_text("Checking this browser")).to_be_hidden()
    await expect(turn_on_button(page)).to_be_hidden()
    await plain.close()


async def test_signing_out_ends_the_alerts_of_this_browser(page: Page, app: RunningApp) -> None:
    await turn_on_button(page).click()
    await expect(page.get_by_text("Alerts are on in this browser.")).to_be_visible()

    await page.get_by_role("button", name="Sign out", exact=True).click()
    await page.wait_for_url(f"{app.url}/login")

    assert await endpoints(app.context.database) == []


async def test_the_list_of_settings_says_when_this_browser_blocks_alerts(
    page: Page, app: RunningApp
) -> None:
    await page.goto(f"{app.url}/settings")
    row = page.get_by_role("link", name="Alerts")
    await expect(row).to_contain_text("Off")

    await page.evaluate("localStorage.setItem('permission', 'denied')")
    await page.reload()

    await expect(row).to_contain_text("Blocked in this browser")
