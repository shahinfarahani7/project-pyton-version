from __future__ import annotations

import asyncio
import base64
import json

from typing import Any

from pydantic import BaseModel, Field

from edgemint.building_blocks.settings import get_settings
from edgemint.consensus.event_log import log_event
from edgemint.dev import fixtures
from edgemint.dev import worker_task_inputs

try:
    from edgemint.results.text_summarize_constraints import (
        summarize_constraints_from_manifest,
        validate_summarize_data,
    )
    from edgemint.results.validator import extract_task_result_payload
except ImportError:

    def summarize_constraints_from_manifest(_manifest: dict[str, Any]) -> None:
        return None

    def validate_summarize_data(_data: dict[str, Any], *, constraints: Any = None) -> None:
        return None

    def extract_task_result_payload(envelope: dict[str, Any]) -> dict[str, Any]:
        return envelope

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query
from starlette.concurrency import run_in_threadpool

router = APIRouter()


class DevWorkerOutputRequest(BaseModel):
    resultText: str = Field(min_length=1)
    metrics: dict[str, Any] = Field(default_factory=dict)
    resultFileBase64: str | None = None
    resultFileName: str | None = None
    resultMimeType: str | None = None


class DevEnsureTaskInputRequest(BaseModel):
    taskType: str = Field(min_length=1)


class DevTaskFailureRequest(BaseModel):
    errorCode: str = Field(min_length=1, max_length=64)
    detail: str | None = Field(default=None, max_length=500)


def _dev_enabled() -> bool:
    return get_settings().environment in {"development", "test"}


def log_rejected_request(path: str, params: dict[str, Any], status_code: int, detail: Any) -> None:
    """One event for every rejected dev worker request (capability, scope, validation, conflicts)."""
    code = detail if isinstance(detail, str) else str(detail.get("code") if isinstance(detail, dict) else detail)
    assignment_id = params.get("assignment_id")
    task_id = params.get("task_id")
    log_event(
        "error" if status_code >= 500 else "warn",
        "upload",
        "upload.rejected" if "/output" in path or path.endswith("/fail") else "api.rejected",
        f"{status_code} {code[:200]}",
        outcome="failure",
        task_id=str(task_id) if task_id else None,
        assignment_id=str(assignment_id) if assignment_id else None,
        error_code=code[:96],
        statusCode=status_code,
        path=path[:200],
    )


@router.get("/v1/dev/worker/tasks/{task_id}/input")
async def worker_task_input(task_id: str, taskType: str | None = None) -> dict:
    if not _dev_enabled():
        raise HTTPException(503, "DEV_WORKER_API_DISABLED")
    if taskType:
        worker_task_inputs.ensure_registered(task_id=task_id, task_type=taskType)
    manifest = worker_task_inputs.input_manifest(task_id)
    if manifest is None:
        raise HTTPException(404, "TASK_INPUT_NOT_FOUND")
    return manifest


@router.get("/v1/dev/worker/tasks/{task_id}/input/content")
async def worker_task_input_content(task_id: str):
    if not _dev_enabled():
        raise HTTPException(503, "DEV_WORKER_API_DISABLED")
    blob = worker_task_inputs.input_content(task_id)
    if blob is None:
        raise HTTPException(404, "TASK_INPUT_CONTENT_NOT_FOUND")
    return worker_task_inputs.content_response(blob)


@router.get("/v1/dev/worker/tasks/{task_id}/result/content")
async def worker_task_result_content(task_id: str):
    if not _dev_enabled():
        raise HTTPException(503, "DEV_WORKER_API_DISABLED")
    blob = worker_task_inputs.result_content(task_id)
    if blob is None:
        raise HTTPException(404, "TASK_RESULT_CONTENT_NOT_FOUND")
    return worker_task_inputs.content_response(blob)


def _verified_upload_device(task_id: str, token: str | None) -> str | None:
    """Device bound to the upload by its capability token, or None when no token was sent."""
    from edgemint.security import assignment_capability

    if token is None:
        if get_settings().assignment_capability_required:
            raise HTTPException(401, "ASSIGNMENT_CAPABILITY_REQUIRED")
        return None
    try:
        capability = assignment_capability.verify(token, assignment_id=task_id)
    except assignment_capability.CapabilityError as exc:
        raise HTTPException(403, exc.code) from exc
    if capability.task_id != task_id:
        raise HTTPException(403, "ASSIGNMENT_CAPABILITY_SCOPE_MISMATCH")
    return capability.device_public_id


@router.post("/v1/dev/worker/tasks/{task_id}/output", status_code=201)
async def worker_task_output(
    task_id: str,
    payload: DevWorkerOutputRequest,
    assignmentToken: str | None = Query(default=None, max_length=1024),
) -> dict:
    if not _dev_enabled():
        raise HTTPException(503, "DEV_WORKER_API_DISABLED")
    upload_device = _verified_upload_device(task_id, assignmentToken)
    if fixtures.is_consensus_task(task_id):
        raise HTTPException(409, "CONSENSUS_ASSIGNMENT_ROUTE_REQUIRED")
    manifest = worker_task_inputs.input_manifest(task_id)
    if manifest is None:
        raise HTTPException(404, "TASK_INPUT_NOT_FOUND")
    structured_raw = payload.metrics.get("structuredResultJson")
    if isinstance(structured_raw, str) and structured_raw.strip():
        try:
            envelope = json.loads(structured_raw)
        except json.JSONDecodeError as exc:
            raise HTTPException(422, "STRUCTURED_RESULT_INVALID_JSON") from exc
        if not isinstance(envelope, dict):
            raise HTTPException(422, "STRUCTURED_RESULT_INVALID_JSON")
        task_type = str(manifest.get("taskType", ""))
        if task_type == "text.summarize":
            extracted = extract_task_result_payload(envelope)
            data = extracted.get("data")
            if not isinstance(data, dict):
                raise HTTPException(422, "SUMMARIZE_RESULT_INVALID_SHAPE")
            constraints = summarize_constraints_from_manifest(manifest)
            from edgemint.results.text_summarize_constraints import normalize_summarize_data

            outcome = validate_summarize_data(normalize_summarize_data(data), constraints)
            if not outcome.passed:
                detail = outcome.blocking_violations[0]
                rejection = {
                    "code": "SUMMARIZE_OUTPUT_REJECTED",
                    "detail": detail,
                    "violations": list(outcome.blocking_violations),
                }
                existing = fixtures.dev_task_by_id(task_id)
                if existing is not None and existing.get("lifecycleStatus") == "succeeded":
                    raise HTTPException(422, rejection)
                fixtures.reject_dev_task_output(
                    task_id,
                    reason_code="SUMMARIZE_OUTPUT_REJECTED",
                    reason_detail=detail,
                )
                raise HTTPException(422, rejection)
    result_file_bytes = None
    if payload.resultFileBase64:
        try:
            result_file_bytes = base64.b64decode(payload.resultFileBase64)
        except ValueError as exc:
            raise HTTPException(422, "RESULT_FILE_INVALID_BASE64") from exc
    try:
        newly_succeeded = worker_task_inputs.record_output(
            task_id=task_id,
            result_text=payload.resultText,
            metrics=payload.metrics,
            result_file_bytes=result_file_bytes,
            result_file_name=payload.resultFileName,
            result_mime_type=payload.resultMimeType,
        )
    except ValueError as exc:
        if str(exc) == "STORAGE_LIMIT_EXCEEDED":
            raise HTTPException(413, "STORAGE_LIMIT_EXCEEDED") from exc
        raise
    fibonai = None
    # The reward goes to the device bound by the capability token. metrics.deviceId
    # is client-reported and never decides who is paid.
    if newly_succeeded and upload_device is not None:
        from edgemint.dev.fibonai_credits import credit_completed_task, points_per_accepted_task

        task = fixtures.dev_task_by_id(task_id)
        reward = task.get("fibonaiWorkerRewardAtomic") if task is not None else None
        if type(reward) is not int or reward <= 0:
            reward = points_per_accepted_task()
        fibonai = await credit_completed_task(
            device_public_id=upload_device,
            task_id=task_id,
            points=reward,
        )
    body: dict[str, Any] = {
        "taskId": task_id,
        "status": "accepted",
        "hasResultFile": bool(result_file_bytes),
    }
    if fibonai is not None:
        body["fibonai"] = fibonai
    elif newly_succeeded and upload_device is None:
        body["fibonaiWithheld"] = "ASSIGNMENT_CAPABILITY_REQUIRED"
    log_event(
        "info",
        "upload",
        "upload.accepted",
        "single-worker result stored",
        outcome="success",
        task_id=task_id,
        device_public_id=upload_device,
        resultChars=len(payload.resultText),
        newlySucceeded=bool(newly_succeeded),
        hasResultFile=bool(result_file_bytes),
    )
    return body


def _consensus_http_error(exc: Exception) -> HTTPException:
    code = getattr(exc, "code", "CONSENSUS_ERROR")
    if code == "CONSENSUS_ASSIGNMENT_UNKNOWN":
        return HTTPException(404, code)
    if code == "CONSENSUS_ASSIGNMENT_DEVICE_MISMATCH":
        return HTTPException(403, code)
    return HTTPException(409, code)


@router.post("/v1/dev/worker/assignments/{assignment_id}/output", status_code=201)
async def consensus_assignment_output(
    assignment_id: str,
    payload: DevWorkerOutputRequest,
    background: BackgroundTasks,
    assignmentToken: str | None = Query(default=None, max_length=1024),
) -> dict:
    """Store one consensus response. The body never reveals peers, scores or the decision."""
    from edgemint.consensus.errors import ConsensusError
    from edgemint.dev import consensus_bridge
    from edgemint.security import assignment_capability

    if not _dev_enabled():
        raise HTTPException(503, "DEV_WORKER_API_DISABLED")
    if assignmentToken is None:
        raise HTTPException(401, "ASSIGNMENT_CAPABILITY_REQUIRED")
    try:
        capability = assignment_capability.verify(assignmentToken, assignment_id=assignment_id)
    except assignment_capability.CapabilityError as exc:
        raise HTTPException(403, exc.code) from exc
    if payload.resultFileBase64:
        raise HTTPException(422, "CONSENSUS_RESULT_FILE_UNSUPPORTED")
    structured = payload.metrics.get("structuredResultJson")
    try:
        _status, session_id = await run_in_threadpool(
            consensus_bridge.record_output,
            assignment_id=assignment_id,
            device_public_id=capability.device_public_id,
            result_text=payload.resultText,
            structured_json=structured if isinstance(structured, str) else None,
        )
    except ConsensusError as exc:
        raise _consensus_http_error(exc) from exc
    log_event(
        "info",
        "upload",
        "upload.consensus_received",
        f"consensus response {_status}",
        outcome="success",
        session_id=session_id,
        assignment_id=assignment_id,
        device_public_id=capability.device_public_id,
        recordStatus=_status,
        resultChars=len(payload.resultText),
        hasStructured=isinstance(structured, str),
    )
    background.add_task(run_in_threadpool, consensus_bridge.advance_and_apply, session_id)
    return {"assignmentId": assignment_id, "status": "received"}


class ConsensusFailureRequest(BaseModel):
    assignmentToken: str = Field(min_length=1, max_length=1024)
    errorCode: str = Field(min_length=1, max_length=64)


@router.post("/internal/dev/consensus/assignments/{assignment_id}/fail", status_code=204)
async def consensus_assignment_failure(assignment_id: str, payload: ConsensusFailureRequest) -> None:
    """worker-registry forwards a worker-reported failure, bound to the device by a capability token."""
    from edgemint.consensus.errors import ConsensusError
    from edgemint.dev import consensus_bridge
    from edgemint.security import assignment_capability

    if not _dev_enabled():
        raise HTTPException(503, "DEV_WORKER_API_DISABLED")
    try:
        capability = assignment_capability.verify(payload.assignmentToken, assignment_id=assignment_id)
    except assignment_capability.CapabilityError as exc:
        raise HTTPException(403, exc.code) from exc
    try:
        _status, session_id = await run_in_threadpool(
            consensus_bridge.record_output,
            assignment_id=assignment_id,
            device_public_id=capability.device_public_id,
            result_text=None,
            structured_json=None,
            error_code=payload.errorCode,
        )
    except ConsensusError as exc:
        raise _consensus_http_error(exc) from exc
    log_event(
        "warn",
        "upload",
        "upload.consensus_worker_failure",
        f"worker reported failure {payload.errorCode}",
        outcome="failure",
        session_id=session_id,
        assignment_id=assignment_id,
        device_public_id=capability.device_public_id,
        error_code=payload.errorCode,
        recordStatus=_status,
    )
    await run_in_threadpool(consensus_bridge.advance_and_apply, session_id)


@router.get("/internal/dev/consensus/metrics")
async def consensus_metrics() -> dict[str, Any]:
    from edgemint.dev import consensus_bridge

    if not _dev_enabled():
        raise HTTPException(503, "DEV_WORKER_API_DISABLED")
    return consensus_bridge.metrics_snapshot()


@router.post("/internal/dev/tasks/{task_id}/fail", status_code=204)
async def report_worker_task_failure(task_id: str, payload: DevTaskFailureRequest) -> None:
    """Mark a portal task failed after every worker that received it has errored."""
    if not _dev_enabled():
        raise HTTPException(503, "DEV_WORKER_API_DISABLED")
    detail = (payload.detail or payload.errorCode).strip()
    updated = fixtures.reject_dev_task_output(
        task_id,
        reason_code=payload.errorCode,
        reason_detail=detail,
    )
    if updated:
        return
    if fixtures.dev_task_by_id(task_id) is None:
        raise HTTPException(404, "TASK_NOT_FOUND")


@router.post("/internal/dev/tasks/{task_id}/running", status_code=204)
async def report_worker_task_running(task_id: str) -> None:
    """Mark a portal task running when a worker has taken it or started it."""
    if not _dev_enabled():
        raise HTTPException(503, "DEV_WORKER_API_DISABLED")
    if fixtures.mark_dev_task_running(task_id):
        return
    raise HTTPException(404, "TASK_NOT_FOUND")


@router.post("/internal/dev/tasks/{task_id}/ensure-input", status_code=204)
async def ensure_worker_task_input(task_id: str, payload: DevEnsureTaskInputRequest) -> None:
    if not _dev_enabled():
        raise HTTPException(503, "DEV_WORKER_API_DISABLED")
    worker_task_inputs.ensure_registered(task_id=task_id, task_type=payload.taskType)


def cancel_monitor_task(task_id: str) -> dict[str, Any]:
    """Cancel a dev task in this process and stop worker delivery."""
    if not _dev_enabled():
        raise HTTPException(503, "DEV_WORKER_API_DISABLED")
    workspace_id = fixtures.find_task_workspace(task_id)
    if workspace_id is None:
        raise HTTPException(404, "TASK_NOT_FOUND")
    task = fixtures.cancel_dev_task(workspace_id, task_id)
    if task is None:
        raise HTTPException(404, "TASK_NOT_FOUND")
    return {
        "id": task["id"],
        "workspaceId": str(workspace_id),
        "taskType": task.get("taskType"),
        "lifecycleStatus": task.get("lifecycleStatus"),
        "executionStatus": task.get("executionStatus"),
    }


@router.post("/internal/dev/tasks/{task_id}:cancel")
async def cancel_monitor_task_route(task_id: str) -> dict[str, Any]:
    return cancel_monitor_task(task_id)


@router.get("/v1/dev/worker/devices/{device_id}/fibonai")
async def worker_fibonai_balance(device_id: str) -> dict[str, Any]:
    if not _dev_enabled():
        raise HTTPException(503, "DEV_WORKER_API_DISABLED")
    from edgemint.dev.fibonai_credits import balance_for_device

    balance = await balance_for_device(device_id)
    if balance is None:
        raise HTTPException(404, "DEVICE_NOT_FOUND")
    return balance


@router.get("/internal/dev/tasks")
async def list_monitor_tasks() -> dict[str, Any]:
    if not _dev_enabled():
        raise HTTPException(503, "DEV_WORKER_API_DISABLED")
    return {"items": fixtures.monitor_task_rows()}


@router.post("/internal/dev/sync-worker-queue")
async def sync_worker_queue() -> dict[str, Any]:
    if not _dev_enabled():
        raise HTTPException(503, "DEV_WORKER_API_DISABLED")
    from edgemint.dev import fixtures

    counts = await asyncio.to_thread(fixtures.sync_all_pending_tasks_to_worker)
    return {"status": "synced", **counts}
