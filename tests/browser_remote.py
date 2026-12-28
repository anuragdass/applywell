import os
import socket
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path
from typing import NamedTuple

from playwright.async_api import Browser, Playwright


class Remote(NamedTuple):
    browser: Browser
    port: int

    async def contexts(self) -> int:
        session = await self.browser.new_browser_cdp_session()
        found = await session.send("Target.getBrowserContexts")
        await session.detach()
        return len(found["browserContextIds"])

    async def has_no_context(self) -> bool:
        return await self.contexts() == 0


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port: int = listener.getsockname()[1]
        return port


async def launch(playwright: Playwright, port: int, *arguments: str) -> Browser:
    return await playwright.chromium.launch(args=[f"--remote-debugging-port={port}", *arguments])


def _drivers() -> Iterator[int]:
    for entry in Path("/proc").glob("[0-9]*"):
        with suppress(FileNotFoundError, ProcessLookupError):
            if b"run-driver" in (entry / "cmdline").read_bytes():
                yield int(entry.name)


def _parent(pid: int) -> int:
    # The name, in brackets, may hold spaces; the parent is the second field after it.
    return int(Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[1])


def _descends_from(pid: int, ancestor: int) -> bool:
    with suppress(FileNotFoundError, ProcessLookupError):
        while pid > 1:
            pid = _parent(pid)
            if pid == ancestor:
                return True
    return False


def drivers_below(ancestor: int) -> int:
    return sum(_descends_from(pid, ancestor) for pid in _drivers())


def drivers_in_group(group: int) -> int:
    # Also finds one whose parent has ended.
    found = 0
    for pid in _drivers():
        with suppress(ProcessLookupError):
            found += os.getpgid(pid) == group
    return found
