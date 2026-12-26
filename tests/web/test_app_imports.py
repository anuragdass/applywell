import asyncio
import sys

PROBE = """
import sys

import applywell.web.app

model_packages = ("langchain", "langgraph", "langsmith", "applywell.chains")
print(sorted(name for name in sys.modules if name.startswith(model_packages)))
"""


async def test_the_web_application_loads_no_model_library() -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", PROBE, stdout=asyncio.subprocess.PIPE
    )
    async with asyncio.timeout(60):
        output, _ = await process.communicate()

    assert (process.returncode, output.decode().strip()) == (0, "[]")
