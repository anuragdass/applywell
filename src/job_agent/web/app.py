import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable

from fastapi import Depends, FastAPI
from starlette.middleware.body_limit import RequestBodyLimitMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.staticfiles import StaticFiles

from job_agent import PRODUCT_NAME
from job_agent.web.context import AppContext
from job_agent.web.dependencies import verify_csrf_token
from job_agent.web.errors import register_error_handlers
from job_agent.web.middleware.access import AccessMiddleware
from job_agent.web.middleware.headers import SecurityHeadersMiddleware
from job_agent.web.routes import auth, events, health, overview
from job_agent.web.templating import STATIC_DIRECTORY

MAX_BODY_BYTES = 16 * 1024

logger = logging.getLogger(__name__)


def create_app(context: AppContext, stop_server: Callable[[], None]) -> FastAPI:
    def stop_if_listener_failed(listening: asyncio.Task[None]) -> None:
        if listening.cancelled():
            return
        logger.critical(
            "The database listener failed, stopping the server", exc_info=listening.exception()
        )
        stop_server()

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        context.presence.start()
        listening = asyncio.create_task(context.listener.run())
        listening.add_done_callback(stop_if_listener_failed)
        try:
            yield
        finally:
            context.broker.close()
            context.presence.stop()
            listening.cancel()
            await asyncio.wait([listening])
            await context.database.dispose()

    app = FastAPI(
        title=PRODUCT_NAME,
        lifespan=lifespan,
        dependencies=[Depends(verify_csrf_token)],
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.context = context
    app.add_middleware(RequestBodyLimitMiddleware, max_body_size=MAX_BODY_BYTES)
    app.add_middleware(AccessMiddleware)
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=list(context.settings.allowed_hosts),
        www_redirect=False,
    )
    app.add_middleware(SecurityHeadersMiddleware)
    register_error_handlers(app)
    app.mount("/static", StaticFiles(directory=STATIC_DIRECTORY), name="static")
    for module in (auth, overview, events, health):
        app.include_router(module.router)
    return app
