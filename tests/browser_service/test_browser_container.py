import asyncio
import hashlib
import os
import socket
import sys
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import uuid4

import httpx2
import pytest
from playwright.async_api import BrowserContext, Error, FilePayload, Frame, Page, expect
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus
from websockets.typing import Origin

from applywell.clients.browser import (
    BrowserGoneError,
    BrowserSessions,
    BrowserSessionTimeoutError,
    BrowserUnreachableError,
)
from applywell.config import BrowserKind, Settings
from applywell.web.file_rules import RESUME_FILE
from tests.browser_service.probe import Answer, Question
from tests.conftest import eventually

# A skip, not a missing file, in the suite that runs without these containers.
pytestmark = pytest.mark.skipif(
    not os.environ.get("BROWSER_SERVICE_TESTS"), reason="needs the browser-tests containers"
)

PRACTICE = "http://practice.test/"
RESUME = b"%PDF-1.7 an invented resume"
# A port the browser may use, so that only the address keeps it away.
NEIGHBOUR_PORT = 443
CONTROL_PORT = 9223
PROBE_PORT = 9300
HOST_PROBE_PORT = 9301
WATCH_PROBE_PORT = 9302
# Longer than the watch allows a browser to stay silent.
ASLEEP_SECONDS = 45
REFUSED_BY_RULE = {"EACCES", "EHOSTUNREACH", "EPERM"}
# One address in every range that no page and no taken-over browser may reach.
PRIVATE_ADDRESSES = (
    "0.1.2.3",
    "10.0.0.1",
    "100.100.100.200",
    "127.0.0.2",
    "168.63.129.16",
    "169.254.169.254",
    "172.16.0.1",
    "192.0.0.1",
    "192.0.2.1",
    "192.88.99.1",
    "192.168.1.1",
    "198.18.0.1",
    "198.51.100.1",
    "203.0.113.1",
    "240.0.0.1",
)
MULTICAST_ADDRESS = "224.0.0.1"
ORPHAN = """
import asyncio
from applywell.clients.browser import BrowserSessions
from applywell.config import Settings

async def main():
    async with BrowserSessions(Settings()).session() as context:
        page = await context.new_page()
        await page.goto("http://practice.test/")
        print("open", flush=True)
        await asyncio.sleep(600)

asyncio.run(main())
"""


@dataclass(frozen=True)
class Box:
    """A container that holds a browser."""

    kind: BrowserKind
    host: str
    programs: frozenset[str]


CHROMIUM = Box("chromium", "browser", frozenset({"Xvfb", "bash", "chrome", "socat"}))
LIGHTPANDA = Box("lightpanda", "lightpanda", frozenset({"bash", "lightpanda"}))
in_each_browser = pytest.mark.parametrize(
    "box", [CHROMIUM, LIGHTPANDA], ids=["chromium", "lightpanda"], indirect=True
)


@pytest.fixture
def box(request: pytest.FixtureRequest) -> Box:
    chosen = getattr(request, "param", CHROMIUM)
    assert isinstance(chosen, Box)
    return chosen


@pytest.fixture
def box_settings(settings: Settings, box: Box) -> Settings:
    return settings.model_copy(update={"browser_provider": box.kind})


@pytest.fixture
def sessions(box_settings: Settings) -> BrowserSessions:
    return BrowserSessions(box_settings)


class Contents:
    def __init__(self, context: BrowserContext) -> None:
        self._context = context

    async def count(self) -> tuple[int, int, int]:
        browser = self._context.browser
        assert browser is not None
        session = await browser.new_browser_cdp_session()
        contexts = await session.send("Target.getBrowserContexts")
        targets = await session.send("Target.getTargets")
        processes = await session.send("SystemInfo.getProcessInfo")
        await session.detach()
        return (
            len(contexts["browserContextIds"]),
            sum(target["type"] in ("page", "iframe") for target in targets["targetInfos"]),
            sum(process["type"] == "renderer" for process in processes["processInfo"]),
        )


async def only_this_session_remains(sessions: BrowserSessions) -> tuple[int, int, int]:
    async with sessions.session() as context:
        contents = Contents(context)

        async def alone() -> bool:
            return await contents.count() == (1, 0, 0)

        await eventually(alone)
        return await contents.count()


async def fill_and_send(form: Page | Frame, resume: FilePayload | Path) -> None:
    await form.get_by_label("Full name").fill("Asha Testwell")
    await form.get_by_label("Country").select_option("India")
    await form.get_by_label("I agree").check()
    await form.get_by_label("Resume").set_input_files(resume)
    await form.get_by_role("button", name="Send").click()
    sent = form.get_by_role("listitem")
    await expect(sent).to_have_text(
        [
            "name=Asha Testwell",
            "country=India",
            "agreed=yes",
            f"resume=resume.pdf {hashlib.sha256(RESUME).hexdigest()}",
        ]
    )


@in_each_browser
@pytest.mark.parametrize("as_path", [False, True], ids=["bytes", "path"])
async def test_a_form_and_one_in_a_frame_of_another_origin_are_filled_and_sent(
    sessions: BrowserSessions, tmp_path: Path, as_path: bool
) -> None:
    path = tmp_path / "resume.pdf"
    path.write_bytes(RESUME)
    resume = path if as_path else FilePayload(name=path.name, mimeType="", buffer=RESUME)

    async with sessions.session() as context:
        page = await context.new_page()
        await page.goto(PRACTICE)
        framed = page.frame(url="http://frame.test/framed")
        assert framed is not None
        await fill_and_send(framed, resume)
        await fill_and_send(page.main_frame, resume)


@in_each_browser
async def test_two_sessions_share_nothing(sessions: BrowserSessions) -> None:
    async with sessions.session() as first, sessions.session() as second:
        one, other = await first.new_page(), await second.new_page()
        await one.goto(PRACTICE)
        await one.evaluate("document.cookie = 'who=first'; localStorage.who = 'first'")
        await other.goto(PRACTICE)

        assert await other.evaluate("[document.cookie, localStorage.length]") == ["", 0]
        assert await second.cookies() == []
        assert second.pages == [other]


async def open_and_leave(sessions: BrowserSessions, way: str, limited: BrowserSessions) -> None:
    async with (limited if way == "too long" else sessions).session() as context:
        page = await context.new_page()
        await page.goto(PRACTICE)
        await page.evaluate("alert('a'); confirm('b'); window.open('/'); window.open('/')")
        if way == "failed":
            raise ValueError(way)
        if way == "too long":
            await page.goto(f"{PRACTICE}never", timeout=0)
        if way == "cancelled":
            current = asyncio.current_task()
            assert current is not None
            current.cancel()
            await asyncio.sleep(1)


async def test_fifty_sessions_leave_nothing(sessions: BrowserSessions, settings: Settings) -> None:
    limited = BrowserSessions(settings.model_copy(update={"browser_session_seconds": 2}))
    expected = {
        "finished": type(None),
        "failed": ValueError,
        "too long": BrowserSessionTimeoutError,
        "cancelled": asyncio.CancelledError,
    }
    before = await only_this_session_remains(sessions)

    for number in range(50):
        way = list(expected)[number % len(expected)]
        task = asyncio.create_task(open_and_leave(sessions, way, limited))
        await asyncio.wait([task])
        ended = asyncio.CancelledError() if task.cancelled() else task.exception()
        assert isinstance(ended, expected[way])

    assert await only_this_session_remains(sessions) == before


async def test_a_killed_application_leaves_no_session_behind(sessions: BrowserSessions) -> None:
    orphan = await asyncio.create_subprocess_exec(
        sys.executable, "-c", ORPHAN, stdout=asyncio.subprocess.PIPE
    )
    assert orphan.stdout is not None
    async with asyncio.timeout(30):
        assert await orphan.stdout.readline() == b"open\n"

    orphan.kill()
    await orphan.wait()

    await only_this_session_remains(sessions)


async def ask(host: str, port: int, question: Question) -> Answer:
    async with asyncio.timeout(60):
        while True:
            try:
                reader, writer = await asyncio.open_connection(host, port)
                writer.write(question.model_dump_json().encode() + b"\n")
                answer = await reader.read()
                writer.close()
                if answer:
                    return Answer.model_validate_json(answer)
            except OSError:
                pass
            # The probe shares the browser's container and comes back with it.
            await asyncio.sleep(0.5)


async def from_the_browser(box: Box, question: Question) -> Answer:
    return await ask(box.host, PROBE_PORT, question)


@in_each_browser
@pytest.mark.parametrize("as_path", [False, True], ids=["bytes", "path"])
async def test_an_uploaded_file_is_not_left_in_the_browser(
    sessions: BrowserSessions, box: Box, tmp_path: Path, as_path: bool
) -> None:
    marker = f"uploaded-{uuid4().hex}"
    path = tmp_path / "resume.pdf"
    path.write_text(marker * (RESUME_FILE.max_bytes // len(marker)))
    resume = path if as_path else FilePayload(name=path.name, mimeType="", buffer=path.read_bytes())
    look = Question(ask="find", marker=marker)

    async with sessions.session() as context:
        page = await context.new_page()
        await page.goto(PRACTICE)
        await page.get_by_label("Resume").first.set_input_files(resume)
        await page.get_by_role("button", name="Send").first.click()
        await expect(page.get_by_role("listitem").last).to_contain_text("resume=resume.pdf")
        assert (await from_the_browser(box, look)).found == []

    assert (await from_the_browser(box, look)).found == []


async def test_the_search_for_uploads_would_find_one(box: Box) -> None:
    # The name of the browser's program is in the lock it writes into its profile.
    found = await from_the_browser(box, Question(ask="find", marker="chrome"))

    assert found.found != []


@in_each_browser
async def test_the_browser_refuses_every_private_range(box: Box) -> None:
    questions = [
        Question(ask=way, host=address, port=port)
        for address in PRIVATE_ADDRESSES
        for way, port in (("tcp", 80), ("udp", 443))
    ]
    questions.append(Question(ask="udp", host=MULTICAST_ADDRESS, port=443))
    questions.append(Question(ask="tcp", host="::1", port=80))

    answers = await asyncio.gather(*(from_the_browser(box, each) for each in questions))

    assert [
        (each.ask, each.host, answer.outcome)
        for each, answer in zip(questions, answers, strict=True)
        if answer.outcome not in REFUSED_BY_RULE
    ] == []


@in_each_browser
async def test_only_the_web_ports_are_open_to_the_browser(box: Box) -> None:
    async def outcome(way: Literal["tcp", "udp"], host: str, port: int) -> str:
        return (await from_the_browser(box, Question(ask=way, host=host, port=port))).outcome

    public = "practice.test"

    assert await outcome("tcp", public, 80) == "open"
    assert await outcome("tcp", public, 443) == "open"
    assert await outcome("udp", public, 443) == "answered"
    assert await outcome("tcp", public, 8080) in REFUSED_BY_RULE
    assert await outcome("udp", public, 5000) in REFUSED_BY_RULE
    assert await outcome("tcp", "127.0.0.1", 9222) in REFUSED_BY_RULE
    assert await outcome("tcp", "127.0.0.1", 9223) in REFUSED_BY_RULE


@in_each_browser
async def test_the_host_cannot_take_control(box: Box) -> None:
    network = os.environ["BROWSER_TEST_NETWORK"]
    browser = (await addresses_of(box.host))[0]
    question = Question(ask="tcp", host=browser, port=CONTROL_PORT)

    answer = await ask(f"{network}.1", HOST_PROBE_PORT, question)

    assert answer.outcome in REFUSED_BY_RULE


@in_each_browser
async def test_no_process_of_the_browser_has_a_capability(
    sessions: BrowserSessions, box: Box
) -> None:
    async with sessions.session() as context:
        page = await context.new_page()
        await page.goto(PRACTICE)
        found = (await from_the_browser(box, Question(ask="processes"))).processes

    assert {process.name for process in found} == box.programs
    assert [process for process in found if process.capabilities] == []
    assert [process for process in found if not process.no_new_privileges] == []
    assert {process.user for process in found if process.name != "bash"} <= {10002, 10003}


async def test_a_download_is_refused(sessions: BrowserSessions) -> None:
    async with sessions.session() as context:
        page = await context.new_page()
        await page.goto(PRACTICE)
        async with page.expect_download() as download:
            await page.evaluate("location.href = '/download'")

        with pytest.raises(Error, match="accept_downloads"):
            await (await download.value).path()


async def test_what_a_person_takes_over_is_always_in_chromium(settings: Settings) -> None:
    both = BrowserSessions(settings.model_copy(update={"browser_provider": "lightpanda"}))

    async with both.session() as filling, both.session("chromium") as shown:
        agents = [
            await (await context.new_page()).evaluate("navigator.userAgent")
            for context in (filling, shown)
        ]

    assert "Lightpanda" in agents[0]
    assert "Chrome" in agents[1]


async def test_the_sandbox_of_the_browser_is_on(sessions: BrowserSessions) -> None:
    async with sessions.session() as context:
        page = await context.new_page()
        await page.goto("chrome://sandbox")

        await expect(page.locator("body")).to_contain_text("You are adequately sandboxed")


class Neighbour:
    def __init__(self) -> None:
        self.connections = 0

    def accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        writer.close()


@pytest.fixture
async def neighbour() -> AsyncGenerator[Neighbour]:
    neighbour = Neighbour()
    server = await asyncio.start_server(neighbour.accept, "0.0.0.0", NEIGHBOUR_PORT)  # noqa: S104
    async with server:
        yield neighbour


async def addresses_of(host: str) -> list[str]:
    found = await asyncio.get_running_loop().getaddrinfo(
        host, None, family=socket.AF_INET, type=socket.SOCK_STREAM
    )
    return sorted({str(entry[4][0]) for entry in found})


async def forbidden_targets(box: Box) -> list[str]:
    browser = (await addresses_of(box.host))[0]
    subnet = browser.rsplit(".", 1)[0]
    hosts = [
        f"{address}:{port}"
        for name, port in (("db", 5432), ("redis", 6379), (socket.gethostname(), NEIGHBOUR_PORT))
        for address in await addresses_of(name)
    ]
    for address in ("127.0.0.1", "[::1]", "localhost", "0.0.0.0", browser, "rebind.test"):  # noqa: S104
        hosts += [f"{address}:9222", f"{address}:9223"]
    hosts += [f"{box.host}:9222", f"{box.host}:9223"]
    # The gateway of the browser's network is the host; the others are cloud and private ranges.
    hosts += [f"{subnet}.1:80", f"{subnet}.1:8000", "169.254.169.254:80", "100.100.100.200:80"]
    hosts += ["practice.test:8080", "168.63.129.16:80"]
    hosts += ["10.0.0.1:80", "192.168.1.1:80", "192.168.65.254:80", "[::ffff:127.0.0.1]:9222"]
    return [f"http://{host}/json/version" for host in hosts]


@in_each_browser
async def test_a_page_reaches_nothing_private(
    sessions: BrowserSessions, box: Box, neighbour: Neighbour
) -> None:
    targets = await forbidden_targets(box)
    reached = []

    async with sessions.session() as context:
        page = await context.new_page()
        for target in targets:
            with pytest.raises(
                Error, match=r"net::ERR_(ADDRESS_UNREACHABLE|NETWORK_ACCESS_DENIED)|CouldntConnect"
            ):
                await page.goto(target, timeout=5000)
        page = await context.new_page()
        await page.goto(PRACTICE)
        for target in targets:
            if await page.evaluate(
                "url => fetch(url, {mode: 'no-cors', signal: AbortSignal.timeout(3000)})"
                ".then(() => true, () => false)",
                target,
            ):
                reached.append(target)

        await expect(page).to_have_title("Practice")
    assert reached == []
    assert neighbour.connections == 0


@in_each_browser
async def test_nothing_on_the_application_network_is_in_reach(
    box: Box, neighbour: Neighbour
) -> None:
    async def outcome(host: str, port: int) -> str:
        return (await from_the_browser(box, Question(ask="tcp", host=host, port=port))).outcome

    # This container stands where the browser's worker does: on both networks.
    services = [("db", 5432), ("redis", 6379), (socket.gethostname(), NEIGHBOUR_PORT)]
    browser_network = os.environ["BROWSER_TEST_NETWORK"]
    addresses = [
        (address, port)
        for name, port in services
        for address in await addresses_of(name)
        if not address.startswith(f"{browser_network}.")
    ]

    assert len(addresses) == len(services)
    assert [await outcome(*each) for each in addresses] == ["EHOSTUNREACH"] * len(addresses)
    assert [await outcome(name, port) for name, port in services[:2]] == ["gaierror"] * 2
    assert neighbour.connections == 0


async def test_a_page_cannot_open_the_control_channel(sessions: BrowserSessions, box: Box) -> None:
    address = (await addresses_of(box.host))[0]
    async with httpx2.AsyncClient() as http:
        found = await http.get(f"http://{address}:{CONTROL_PORT}/json/version")
    path = found.json()["webSocketDebuggerUrl"].partition("/devtools/")[2]

    async with sessions.session() as context:
        page = await context.new_page()
        await page.goto(PRACTICE)
        for host in ("127.0.0.1:9222", f"{address}:9223", "rebind.test:9223"):
            opened = await page.evaluate(
                "url => new Promise(done => { const socket = new WebSocket(url);"
                " socket.onopen = () => done(true); socket.onerror = () => done(false); })",
                f"ws://{host}/devtools/{path}",
            )
            assert opened is False, host


async def test_the_browser_refuses_a_host_name_and_an_origin(box: Box) -> None:
    address = (await addresses_of(box.host))[0]
    url = f"http://{address}:{CONTROL_PORT}/json/version"
    async with httpx2.AsyncClient() as http:
        named = await http.get(url, headers={"Host": "rebind.test:9223"})
        control = (await http.get(url)).json()["webSocketDebuggerUrl"]

    assert named.status_code == 500
    with pytest.raises(InvalidStatus):
        async with connect(control, origin=Origin("http://practice.test")):
            pytest.fail("a page's origin was accepted")


async def test_an_open_session_goes_on_after_the_computer_slept(
    sessions: BrowserSessions, box: Box
) -> None:
    async with sessions.session() as context:
        page = await context.new_page()
        await page.goto(PRACTICE)
        nap = Question(ask="sleep", seconds=ASLEEP_SECONDS)
        await ask(box.host, WATCH_PROBE_PORT, nap)
        # A watch that counts the time it slept would end the container about now.
        await asyncio.sleep(3)

        await page.reload()
        await expect(page).to_have_title("Practice")


# The probe ends with the browser's container, so what replaces that container comes last.
@in_each_browser
async def test_a_frozen_browser_is_replaced(box: Box, box_settings: Settings) -> None:
    def waiting(seconds: float) -> BrowserSessions:
        changes = {"browser_connect_timeout_seconds": seconds}
        return BrowserSessions(box_settings.model_copy(update=changes))

    quick, patient = waiting(5), waiting(90)
    await from_the_browser(box, Question(ask="freeze"))

    with pytest.raises(BrowserUnreachableError):
        async with quick.session():
            pytest.fail("a stopped browser answered")

    async with patient.session() as context:
        page = await context.new_page()
        await page.goto(PRACTICE)
        await expect(page).to_have_title("Practice")


async def test_a_killed_browser_is_named_and_comes_back(sessions: BrowserSessions) -> None:

    async def use_after_the_crash() -> None:
        async with sessions.session() as context:
            page = await context.new_page()
            browser = context.browser
            assert browser is not None
            control = await browser.new_browser_cdp_session()
            with pytest.raises(Error):
                await control.send("Browser.crash")
            await page.goto(PRACTICE)

    with pytest.raises(BrowserGoneError):
        await use_after_the_crash()

    async with sessions.session() as context:
        page = await context.new_page()
        await page.goto(PRACTICE)
        await expect(page).to_have_title("Practice")
