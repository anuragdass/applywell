from fastapi import APIRouter, Request
from starlette.responses import RedirectResponse, Response

from job_agent.db.agent_state import get_agent_state, set_paused
from job_agent.schemas.agent import AgentState
from job_agent.web.context import AppContext
from job_agent.web.dependencies import Context, DatabaseSession
from job_agent.web.templating import templates

router = APIRouter()


def agent_status_fragment(request: Request, context: AppContext, agent: AgentState) -> Response:
    return templates.TemplateResponse(
        request,
        "partials/agent_status_update.html",
        {"agent": agent, "worker": context.presence.status},
    )


@router.get("/")
async def show_overview(request: Request, context: Context, session: DatabaseSession) -> Response:
    return templates.TemplateResponse(
        request,
        "overview.html",
        {"agent": await get_agent_state(session), "worker": context.presence.status},
    )


@router.get("/agent/status")
async def show_agent_status(
    request: Request, context: Context, session: DatabaseSession
) -> Response:
    return agent_status_fragment(request, context, await get_agent_state(session))


async def change_paused(
    request: Request, context: AppContext, session: DatabaseSession, paused: bool
) -> Response:
    agent = await set_paused(session, paused)
    if "hx-request" not in request.headers:
        return RedirectResponse("/", status_code=303)
    return agent_status_fragment(request, context, agent)


@router.post("/agent/pause")
async def pause_agent(request: Request, context: Context, session: DatabaseSession) -> Response:
    return await change_paused(request, context, session, paused=True)


@router.post("/agent/resume")
async def resume_agent(request: Request, context: Context, session: DatabaseSession) -> Response:
    return await change_paused(request, context, session, paused=False)
