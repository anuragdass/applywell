import asyncio
import re
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from uuid import UUID, uuid4

import httpx2

from applywell.schemas.stored_resumes import ResumeSummary
from applywell.services.resumes import find_resume
from applywell.web.journey import Journey
from applywell.web.setup_steps import RESUME
from tests.web.conftest import EMAIL, RunningApp

PATH = Journey.SETUP.path_of(RESUME)
BOUNDARY = "invented-boundary"
CONTENT_TYPE = f"multipart/form-data; boundary={BOUNDARY}"
PDF = b"%PDF-1.7\ninvented resume of Meera Inventedson"
WORD = b"PK\x03\x04invented resume of Meera Inventedson"
HTMX = {"HX-Request": "true"}
SHOWN_RESUME = re.compile(r'name="resume_id" value="([^"]+)"')


@dataclass(frozen=True)
class Part:
    name: str
    content: bytes
    file_name: str | None = None

    def encoded(self) -> bytes:
        disposition = f'form-data; name="{self.name}"'
        if self.file_name is not None:
            disposition += f'; filename="{self.file_name}"'
        head = f"--{BOUNDARY}\r\nContent-Disposition: {disposition}\r\n\r\n"
        return head.encode() + self.content + b"\r\n"


def resume_part(content: bytes = PDF, file_name: str = "resume.pdf") -> Part:
    return Part("resume", content, file_name)


def form_body(token: str, *parts: Part) -> bytes:
    fields = (Part("csrf_token", token.encode()), *parts)
    return b"".join(part.encoded() for part in fields) + f"--{BOUNDARY}--\r\n".encode()


async def send_parts(
    client: httpx2.AsyncClient, token: str, *parts: Part, headers: dict[str, str] | None = None
) -> httpx2.Response:
    return await client.post(
        PATH,
        content=form_body(token, *parts),
        headers={"Content-Type": CONTENT_TYPE, **(headers or {})},
    )


async def send_file(
    client: httpx2.AsyncClient,
    token: str,
    content: bytes = PDF,
    file_name: str = "resume.pdf",
    headers: dict[str, str] | None = None,
) -> httpx2.Response:
    return await send_parts(client, token, resume_part(content, file_name), headers=headers)


async def remove_shown(client: httpx2.AsyncClient, token: str) -> httpx2.Response:
    shown = SHOWN_RESUME.search((await client.get(PATH)).text)
    resume_id = shown[1] if shown else str(uuid4())
    return await client.post(f"{PATH}/remove", data={"csrf_token": token, "resume_id": resume_id})


async def held_back(data: bytes, release: asyncio.Event) -> AsyncGenerator[bytes]:
    half = len(data) // 2
    yield data[:half]
    await release.wait()
    yield data[half:]


async def send_slowly(
    client: httpx2.AsyncClient,
    token: str,
    release: asyncio.Event,
    headers: dict[str, str] | None = None,
) -> httpx2.Response:
    data = form_body(token, resume_part())
    return await client.post(
        PATH,
        content=held_back(data, release),
        headers={
            "Content-Type": CONTENT_TYPE,
            "Content-Length": str(len(data)),
            **(headers or {}),
        },
    )


@dataclass(frozen=True)
class Answer:
    status: int
    headers: dict[str, str]
    text: str


async def raw_upload(
    app: RunningApp,
    cookies: httpx2.Cookies,
    body: bytes,
    declared: int | None,
    headers: dict[str, str] | None = None,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_connection("127.0.0.1", app.port)
    sent = {
        "Host": f"127.0.0.1:{app.port}",
        "Origin": app.url,
        "Cookie": "; ".join(f"{name}={value}" for name, value in cookies.items()),
        "Content-Type": CONTENT_TYPE,
        **(
            {"Transfer-Encoding": "chunked"}
            if declared is None
            else {"Content-Length": str(declared)}
        ),
        **(headers or {}),
    }
    head = "".join(f"{name}: {value}\r\n" for name, value in sent.items())
    writer.write(f"POST {PATH} HTTP/1.1\r\n{head}\r\n".encode() + body)
    await writer.drain()
    return reader, writer


async def read_answer(reader: asyncio.StreamReader) -> Answer:
    async with asyncio.timeout(10):
        head = (await reader.readuntil(b"\r\n\r\n")).decode().split("\r\n")
        answered = dict(line.lower().split(": ", 1) for line in head[1:] if line)
        text = await reader.readexactly(int(answered.get("content-length", "0")))
    return Answer(int(head[0].split()[1]), answered, text.decode())


async def answer_before_the_end(
    app: RunningApp,
    cookies: httpx2.Cookies,
    token: str,
    headers: dict[str, str] | None = None,
) -> Answer:
    data = form_body(token, resume_part())
    reader, writer = await raw_upload(app, cookies, data[: len(data) // 2], len(data), headers)
    try:
        return await read_answer(reader)
    finally:
        writer.close()


async def account_of(app: RunningApp, email: str = EMAIL) -> UUID:
    return await app.create_account(email)


async def stored(app: RunningApp, email: str = EMAIL) -> ResumeSummary | None:
    return await find_resume(await account_of(app, email), database=app.context.database)
