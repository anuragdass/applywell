from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from job_agent.web.dependencies import Context

router = APIRouter()


class HealthReport(BaseModel):
    status: Literal["ok"] = "ok"


@router.get("/healthz")
async def check_health(context: Context) -> HealthReport:
    if not context.listener.connected.is_set():
        raise HTTPException(status_code=503)
    await context.database.ping()
    return HealthReport()
