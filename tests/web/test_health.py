import asyncio
import sys

from tests.web.conftest import RunningApp

PROBE = """
import sys

from job_agent.web import health

health.CONTAINER_PORT = int(sys.argv[1])
try:
    health.main()
finally:
    heavy = ("fastapi", "sqlalchemy", "celery", "uvicorn")
    print([name for name in heavy if name in sys.modules])
"""


async def run_probe(port: int) -> tuple[int | None, str]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        PROBE,
        str(port),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    async with asyncio.timeout(20):
        output, _ = await process.communicate()
    return process.returncode, output.decode().strip()


async def test_the_health_probe_reports_health_without_loading_the_application(
    app: RunningApp,
) -> None:
    assert await run_probe(app.port) == (0, "[]")
    assert await run_probe(1) == (1, "[]")
