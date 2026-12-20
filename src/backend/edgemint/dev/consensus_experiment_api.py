"""api-gateway routes for the consensus experiment. The operations service proxies these."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from edgemint.building_blocks.settings import get_settings
from edgemint.dev.consensus_experiment import DEFAULT_MAX_OPEN, MAX_OPEN_LIMIT, ExperimentError, experiment

router = APIRouter(prefix="/internal/dev/consensus-experiment")


class StartExperimentRequest(BaseModel):
    startedBy: str = Field(min_length=1, max_length=128)
    workspaceId: UUID | None = None
    maxOpenTasks: int = Field(default=DEFAULT_MAX_OPEN, ge=1, le=MAX_OPEN_LIMIT)
    maxCases: int | None = Field(default=None, ge=1, le=100)


def _enabled() -> None:
    if get_settings().environment not in {"development", "test"}:
        raise HTTPException(503, "DEV_WORKER_API_DISABLED")


def _http(exc: ExperimentError) -> HTTPException:
    return HTTPException(exc.status, {"code": exc.code, "detail": exc.detail})


@router.post("/start", status_code=201)
async def start_experiment(payload: StartExperimentRequest) -> dict[str, Any]:
    _enabled()
    try:
        run = await run_in_threadpool(
            lambda: experiment().start(
                started_by=payload.startedBy,
                workspace_id=payload.workspaceId,
                max_open_tasks=payload.maxOpenTasks,
                max_cases=payload.maxCases,
            )
        )
    except ExperimentError as exc:
        raise _http(exc) from exc
    return await run_in_threadpool(experiment().status, run.run_id)


@router.post("/stop")
async def stop_experiment() -> dict[str, Any]:
    _enabled()
    try:
        run = await run_in_threadpool(experiment().request_stop)
    except ExperimentError as exc:
        raise _http(exc) from exc
    return await run_in_threadpool(experiment().status, run.run_id)


@router.get("/status")
async def experiment_status(runId: str | None = None) -> dict[str, Any]:
    _enabled()
    return await run_in_threadpool(experiment().status, runId)


@router.get("/report")
async def experiment_report(runId: str | None = None) -> dict[str, Any]:
    _enabled()
    try:
        return await run_in_threadpool(experiment().report, runId)
    except ExperimentError as exc:
        raise _http(exc) from exc


@router.get("/runs")
async def experiment_runs(limit: int = 20) -> dict[str, Any]:
    _enabled()
    return {"items": await run_in_threadpool(experiment().list_runs, max(1, min(limit, 100)))}
