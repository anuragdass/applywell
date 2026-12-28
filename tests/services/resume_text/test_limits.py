import asyncio
import multiprocessing
import os
import signal
import struct
import sys
import time
import traceback
from collections.abc import Iterator
from pathlib import Path
from zipfile import ZIP_BZIP2

import pytest
from celery import Celery

from applywell.config import Settings
from applywell.schemas.resumes import (
    MEBIBYTE,
    ResumeFault,
    ResumeLimits,
    ResumeProblem,
    ResumeText,
)
from applywell.services.resume_text import ResumeReaderError, ResumeTextError, read_resume, sandbox
from applywell.services.resume_text import reader as reader_module
from applywell.services.resume_text.jobs import SandboxJob
from applywell.worker.factory import create_celery
from tests.conftest import eventually
from tests.services.resume_text.checks import assert_refused
from tests.services.resume_text.files import (
    Line,
    Page,
    archive,
    docx,
    fan_out_pdf,
    lines_down,
    paragraph,
    part,
    pdf,
)
from tests.worker.test_worker_processes import running_worker

SMALL = pdf(Page(lines_down(50, 780, "Asha Testperson")))
# PDFium needs about ten seconds for this many separately placed characters.
SLOW = pdf(
    Page([Line(10 + i % 50 * 12, 10 + i // 50, "a") for i in range(40_000)], compressed=True)
)


def sandbox_processes() -> list[int]:
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            command = (entry / "cmdline").read_bytes()
            status = (entry / "stat").read_text()
        except OSError:
            continue
        parent = int(status.rpartition(")")[2].split()[1])
        if parent == os.getpid() and reader_module.SANDBOX_MODULE.encode() in command:
            found.append(int(entry.name))
    return found


async def started_sandbox() -> int:
    async def running() -> bool:
        return bool(sandbox_processes())

    await eventually(running)
    return sandbox_processes()[0]


async def test_a_file_over_the_size_limit_is_refused() -> None:
    await assert_refused(SMALL + bytes(10 * MEBIBYTE), ResumeProblem.TOO_LARGE)


async def test_a_zip_bomb_is_refused_before_it_is_unpacked() -> None:
    bomb = docx(paragraph("Asha"), parts={"word/media/image.bin": bytes(200 * MEBIBYTE)})

    await assert_refused(bomb, ResumeProblem.TOO_LARGE)


async def test_an_oversized_xml_part_is_refused() -> None:
    document = docx(paragraph("Asha") + " " * (9 * MEBIBYTE))

    await assert_refused(document, ResumeProblem.TOO_LARGE)


async def test_an_archive_with_too_many_entries_is_refused() -> None:
    document = docx(paragraph("Asha"), parts={f"word/{number}.xml": "" for number in range(1000)})

    await assert_refused(document, ResumeProblem.TOO_LARGE)


def understating_the_document_size(document: bytes) -> bytes:
    forged = bytearray(document)
    entry = forged.rindex(b"word/document.xml") - 46
    assert forged[entry : entry + 4] == b"PK\x01\x02"
    forged[entry + 24 : entry + 28] = struct.pack("<I", 100)
    return bytes(forged)


def huge_document(mebibytes: int) -> Iterator[bytes]:
    before, after = part("document", f"<w:body>{paragraph('|')}</w:body>").split("|")
    yield before.encode()
    for _ in range(mebibytes):
        yield b"a" * MEBIBYTE
    yield after.encode()


async def test_an_understated_unpacked_size_cannot_get_past_the_limit() -> None:
    parts = {"word/document.xml": huge_document(300)}
    document = understating_the_document_size(docx("", parts=parts))

    # Inflating the whole part would hit the memory cap and be reported as too large.
    await assert_refused(document, ResumeProblem.DAMAGED, ResumeLimits(memory_bytes=192 * MEBIBYTE))


async def test_compression_without_an_output_bound_is_refused() -> None:
    await assert_refused(archive({"a": "a"}, compression=ZIP_BZIP2), ResumeProblem.DAMAGED)


@pytest.mark.parametrize(
    ("declaration", "text"),
    [
        ('<!DOCTYPE d [<!ENTITY name "Asha">]>', "&name;"),
        ("<!DOCTYPE d>", "Asha"),
    ],
    ids=["entity", "document type"],
)
async def test_xml_with_a_document_type_or_an_entity_is_refused(
    declaration: str, text: str
) -> None:
    content = declaration + part("document", f"<w:body>{paragraph(text)}</w:body>")

    await assert_refused(docx("", parts={"word/document.xml": content}), ResumeProblem.DAMAGED)


async def test_endlessly_nested_xml_is_refused() -> None:
    nested = "<w:sdt>" * 100_000 + "</w:sdt>" * 100_000

    await assert_refused(docx(nested), ResumeProblem.DAMAGED)


async def test_a_compressed_page_that_unpacks_without_bound_is_refused() -> None:
    document = pdf(Page(drawing=bytes(200 * MEBIBYTE), compressed=True))

    await assert_refused(document, ResumeProblem.TOO_LARGE)


async def test_a_page_that_expands_without_bound_is_refused() -> None:
    await assert_refused(fan_out_pdf(), ResumeProblem.TOO_LARGE)


async def test_memory_use_is_capped() -> None:
    document = docx(paragraph("Asha") + "<w:p/>" * 1_300_000)

    await assert_refused(
        document, ResumeProblem.TOO_LARGE, ResumeLimits(memory_bytes=128 * MEBIBYTE)
    )
    assert (await read_resume(document)).text == "Asha"


async def test_a_parse_that_runs_too_long_is_stopped_without_blocking_the_event_loop() -> None:
    ticks = 0

    async def tick() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.05)
            ticks += 1

    ticking = asyncio.create_task(tick())
    started = time.monotonic()
    await assert_refused(SLOW, ResumeProblem.TOOK_TOO_LONG, ResumeLimits(timeout_seconds=2))
    elapsed = time.monotonic() - started
    ticking.cancel()

    assert elapsed < 4
    assert ticks > 5
    assert sandbox_processes() == []


async def test_a_cancelled_read_leaves_no_process_behind() -> None:
    reading = asyncio.create_task(read_resume(SLOW))
    await started_sandbox()

    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reading

    assert sandbox_processes() == []


async def test_the_parser_process_receives_no_environment_and_cannot_write_files() -> None:
    reading = asyncio.create_task(read_resume(SLOW))
    process = Path("/proc") / str(await started_sandbox())

    async def confined() -> bool:
        limits = (process / "limits").read_text().splitlines()
        return any(line.split()[:5] == ["Max", "file", "size", "0", "0"] for line in limits)

    await eventually(confined)
    environment = (process / "environ").read_bytes()
    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reading

    assert b"PASSWORD" not in environment
    assert b"SECRET" not in environment


async def test_the_parser_process_has_no_open_files_to_spare_and_dumps_no_core() -> None:
    probe = """
import errno
import resource
import socket
import sys

from applywell.schemas.resumes import ResumeLimits
from applywell.services.resume_text.sandbox import confine

hard = resource.getrlimit(resource.RLIMIT_CORE)[1]
resource.setrlimit(resource.RLIMIT_CORE, (hard, hard))
confine(ResumeLimits())
for attempt in (lambda: open("/proc/self/environ"), socket.socket):
    try:
        attempt()
    except OSError as error:
        sys.stdout.write(f"{errno.errorcode[error.errno]} ")
    else:
        sys.stdout.write("opened ")
sys.stdout.write(str(resource.getrlimit(resource.RLIMIT_CORE)[0]))
"""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        probe,
        stdout=asyncio.subprocess.PIPE,
    )
    async with asyncio.timeout(10):
        output, _ = await process.communicate()

    assert output.decode() == "EMFILE EMFILE 0"


async def test_the_parser_process_ends_itself_if_nothing_stops_it() -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        reader_module.SANDBOX_MODULE,
        SandboxJob.TEXT,
        ResumeLimits(timeout_seconds=1).model_dump_json(),
        stdin=asyncio.subprocess.PIPE,
    )
    async with asyncio.timeout(10):
        status = await process.wait()

    assert status == -signal.SIGALRM


async def test_a_parser_process_killed_for_memory_is_reported_as_too_large() -> None:
    reading = asyncio.create_task(read_resume(SLOW))
    os.kill(await started_sandbox(), signal.SIGKILL)

    with pytest.raises(ResumeTextError) as refusal:
        await reading

    assert refusal.value.problem is ResumeProblem.TOO_LARGE


async def test_a_reader_that_cannot_start_is_not_blamed_on_the_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(reader_module, "SANDBOX_MODULE", "applywell.no_such_module")

    with pytest.raises(ResumeReaderError, match="exit status 1"):
        await read_resume(SMALL)


@pytest.mark.parametrize("fault", [AttributeError, OSError, KeyError, ValueError])
def test_a_fault_in_the_reader_is_passed_on_by_its_type_alone(
    monkeypatch: pytest.MonkeyPatch, fault: type[Exception]
) -> None:
    def broken(data: bytes, limits: ResumeLimits) -> ResumeText:
        raise fault("Asha Testperson")

    monkeypatch.setattr(sandbox, "JOBS", {SandboxJob.TEXT: broken})

    reply = sandbox.reply_to(SandboxJob.TEXT, SMALL, ResumeLimits())

    assert reply == ResumeFault(error_type=fault.__name__)


@pytest.mark.parametrize(
    ("output", "reason"),
    [
        (ResumeFault(error_type="AttributeError").model_dump_json(), "AttributeError"),
        ('{"format":"pdf","text":"Asha Testperson","page_count":0}', "invalid reply"),
        ('{"format":"pdf","text":"Asha Testperson', "invalid reply"),
        ('{"pages":["QXNoYQ=="]}', "another reply"),
    ],
)
async def test_a_failed_reader_is_raised_and_logged_without_resume_text(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, output: str, reason: str
) -> None:
    async def reply(job: SandboxJob, data: bytes, limits: ResumeLimits) -> bytes:
        return output.encode()

    monkeypatch.setattr(reader_module, "_run_sandbox", reply)

    with pytest.raises(ResumeReaderError, match=reason) as failure:
        await read_resume(SMALL)

    assert reason in caplog.text
    assert "Asha" not in caplog.text + "".join(traceback.format_exception(failure.value))
    assert "Asha" not in str(failure.value.__context__)


async def test_the_result_does_not_show_resume_text() -> None:
    resume = await read_resume(SMALL)

    assert "Asha" not in repr(resume)


def _read_in_child() -> None:
    assert asyncio.run(read_resume(SMALL)).text == "Asha Testperson"


async def test_the_reader_works_inside_a_daemonic_process() -> None:
    process = multiprocessing.get_context("spawn").Process(target=_read_in_child, daemon=True)
    process.start()
    await asyncio.to_thread(process.join, 30)

    assert process.exitcode == 0


@pytest.fixture
def celery_app(settings: Settings) -> Celery:
    return create_celery(settings)


async def test_the_reader_works_inside_a_celery_prefork_worker(
    celery_app: Celery, tmp_path: Path
) -> None:
    log = tmp_path / "worker.log"
    async with running_worker(celery_app, log):
        celery_app.send_task("probe.read_resume")

        async def logged() -> bool:
            return "resume read: pdf, 1 page" in log.read_text()

        await eventually(logged)

    assert "Asha" not in log.read_text()
