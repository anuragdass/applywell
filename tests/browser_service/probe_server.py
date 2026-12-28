import asyncio
import errno
import os
import signal
import socket
import sys
from pathlib import Path

from tests.browser_service.probe import Answer, Process, Question

BROWSERS = ("chrome", "lightpanda")
WATCHED = (*BROWSERS, "Xvfb", "socat", "bash")
WAIT_SECONDS = 3


def named(error: OSError) -> str:
    return errno.errorcode.get(error.errno or 0, type(error).__name__)


async def try_tcp(host: str, port: int) -> str:
    try:
        async with asyncio.timeout(WAIT_SECONDS):
            _, writer = await asyncio.open_connection(host, port)
    except TimeoutError:
        return "timeout"
    except OSError as error:
        return named(error)
    writer.close()
    return "open"


async def try_udp(host: str, port: int) -> str:
    loop = asyncio.get_running_loop()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as channel:
        channel.setblocking(False)
        try:
            async with asyncio.timeout(WAIT_SECONDS):
                await loop.sock_connect(channel, (host, port))
                await loop.sock_sendall(channel, b"ping")
                await loop.sock_recv(channel, 4)
        except TimeoutError:
            return "timeout"
        except OSError as error:
            return named(error)
    return "answered"


def numbers_of(name: str) -> list[int]:
    found = []
    for entry in Path("/proc").iterdir():
        try:
            if entry.name.isdigit() and (entry / "comm").read_text().strip() == name:
                found.append(int(entry.name))
        except FileNotFoundError, ProcessLookupError:
            continue
    return found


def status_of(number: int) -> dict[str, str]:
    lines = Path(f"/proc/{number}/status").read_text().splitlines()
    return dict(line.split(":", 1) for line in lines)


def describe(number: int, name: str) -> Process:
    fields = status_of(number)
    return Process(
        name=name,
        user=int(fields["Uid"].split()[0]),
        capabilities=int(fields["CapPrm"], 16) | int(fields["CapBnd"], 16),
        no_new_privileges=fields["NoNewPrivs"].strip() == "1",
    )


# Capabilities held in a user namespace of Chromium's sandbox count only inside it.
def in_the_container_namespace(number: int) -> bool:
    return Path(f"/proc/{number}/uid_map").read_text() == Path("/proc/self/uid_map").read_text()


def processes() -> list[Process]:
    found = []
    for name in WATCHED:
        for number in numbers_of(name):
            try:
                if in_the_container_namespace(number):
                    found.append(describe(number, name))
            except FileNotFoundError, ProcessLookupError:
                continue
    return found


def browser_process() -> int:
    # The first one started; every other process of its name comes from it.
    return min(number for name in BROWSERS for number in numbers_of(name))


async def stop_the_watch(seconds: float) -> None:
    # The shell that start.sh became. A stopped one misses time as it does while a computer sleeps.
    watch = min(numbers_of("bash"))
    os.kill(watch, signal.SIGSTOP)
    try:
        await asyncio.sleep(seconds)
    finally:
        os.kill(watch, signal.SIGCONT)


def files_holding(marker: str) -> list[str]:
    # The browser's own view of the two places it can write to.
    root = Path(f"/proc/{browser_process()}/root")
    found = []
    for directory in ("tmp", "dev/shm"):
        for parent, _, names in os.walk(root / directory, onerror=None):
            for name in names:
                path = Path(parent) / name
                if path.is_file() and marker.encode() in path.read_bytes():
                    found.append(str(path.relative_to(root)))
    return found


async def answer(question: Question) -> Answer:
    match question.ask:
        case "tcp":
            return Answer(outcome=await try_tcp(question.host, question.port))
        case "udp":
            return Answer(outcome=await try_udp(question.host, question.port))
        case "processes":
            return Answer(processes=processes())
        case "find":
            return Answer(found=files_holding(question.marker))
        case "freeze":
            os.kill(browser_process(), signal.SIGSTOP)
            return Answer(outcome="stopped")
        case "sleep":
            await stop_the_watch(question.seconds)
            return Answer(outcome="woke")


async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    question = Question.model_validate_json(await reader.readline())
    writer.write((await answer(question)).model_dump_json().encode())
    writer.close()


async def main() -> None:
    server = await asyncio.start_server(serve, sys.argv[1], int(sys.argv[2]))
    await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
