from __future__ import annotations

import asyncio
import logging
import os
from datetime import UTC, datetime

import httpx
from fastapi import Body, Header, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from edgemint.building_blocks.app import create_service_app
from edgemint.building_blocks.database import transaction
from edgemint.security.problems import request_trace_id
from edgemint.workers.app_events import (
    WorkerAppEventBatch,
    ingest_worker_app_events,
    purge_expired_worker_app_events,
)
from edgemint.workers.app_release import (
    WorkerAppReleaseError,
    resolve_worker_app_release,
    resolve_worker_updates,
)
from edgemint.workers.dependencies import WorkerBearerToken
from edgemint.workers.enrollment import WorkerEnrollmentService
from edgemint.workers.errors import WorkerServiceError
from edgemint.workers.lease_expiry import expire_elapsed_assignment_leases
from edgemint.workers.resource_policy import build_contribution_policy_view
from edgemint.workers.schemas import (
    CreateChallengeRequest,
    DeviceRegistrationRequest,
    HeartbeatRequest,
    RefreshSessionRequest,
    ReplaceWorkerPreferencesRequest,
    SubmitBenchmarkRequest,
)
from edgemint.workers.sessions import resolve_worker_session

_log = logging.getLogger(__name__)


def _rlog(level: str, code: str, message: str, **fields: object) -> None:
    from edgemint.consensus.event_log import log_event

    log_event(level, "registry", code, message, **fields)  # type: ignore[arg-type]


def _execution_time_ms(diagnostics: dict | None) -> int | None:
    if not isinstance(diagnostics, dict):
        return None
    metrics = diagnostics.get("metrics")
    if not isinstance(metrics, dict):
        return None
    elapsed = metrics.get("executionTimeMs")
    if isinstance(elapsed, bool) or not isinstance(elapsed, int):
        return None
    return elapsed


_APP_EVENT_PURGE_EVERY_SWEEPS = 120  # 120 x 30 s = hourly


async def _purge_worker_app_events() -> None:
    async with transaction(isolation="READ COMMITTED") as connection:
        await purge_expired_worker_app_events(connection)


async def _purge_consensus_events() -> None:
    from edgemint.operations.consensus_logs import purge_expired_consensus_events

    async with transaction(isolation="READ COMMITTED") as connection:
        await purge_expired_consensus_events(connection)


async def _expire_leases_forever() -> None:
    sweeps = 0
    while True:
        try:
            await expire_elapsed_assignment_leases()
        except Exception as exc:
            _log.exception("assignment lease expiry sweep failed")
            _rlog("error", "registry.lease_sweep_failed", "assignment lease expiry sweep failed", outcome="failure", exc=exc)
        if sweeps % _APP_EVENT_PURGE_EVERY_SWEEPS == 0:
            try:
                await _purge_worker_app_events()
            except Exception as exc:
                _log.exception("worker app event retention purge failed")
                _rlog("error", "registry.purge_failed", "worker app event purge failed", outcome="failure", exc=exc)
            try:
                await _purge_consensus_events()
            except Exception:
                _log.exception("consensus event retention purge failed")
        try:
            await _rebuild_dev_queue("startup" if sweeps == 0 else "sweep")
        except Exception as exc:
            _log.exception("dev queue rebuild failed")
            _rlog("error", "registry.queue_rebuild_failed", "dev queue rebuild raised", outcome="failure", exc=exc)
        try:
            await _dispatch_waiting_consensus_sessions()
        except Exception as exc:
            _log.exception("consensus dispatch sweep failed")
            _rlog("error", "registry.dispatch_sweep_failed", "consensus dispatch sweep failed", outcome="failure", exc=exc)
        sweeps += 1
        await asyncio.sleep(30)


async def _rebuild_dev_queue(reason: str) -> None:
    """The dev queue is in this process's memory. Ask api-gateway to put pending portal tasks back.

    Runs once at start (a restart empties the queue) and on every sweep, so recovery does not wait for
    a phone poll. Tasks already queued, claimed or delivered are not queued again.
    """
    if not _dev_worker_assignments_enabled():
        return
    from edgemint.dev import worker_assignments

    if reason == "startup":
        _rlog(
            "info",
            "registry.started",
            "worker-registry started with an empty in-memory queue; rebuilding from portal tasks",
            outcome="none",
            bootId=worker_assignments.BOOT_ID,
        )
        restored = await run_in_threadpool(worker_assignments.restore_assignment_leases)
        if restored.get("queued") or restored.get("owned"):
            _rlog(
                "warn",
                "queue.leases_restored",
                "durable assignment leases restored after registry start",
                outcome="success",
                queued=restored.get("queued", 0),
                owned=restored.get("owned", 0),
            )
    counts = await _sync_portal_tasks_to_worker_queue()
    if counts and (counts.get("requeued") or counts.get("inputLost")):
        _rlog(
            "warn" if counts.get("inputLost") else "info",
            "queue.rebuilt",
            "worker queue rebuilt from portal tasks",
            outcome="success",
            reason=reason,
            bootId=worker_assignments.BOOT_ID,
            requeued=counts.get("requeued", 0),
            inputLost=counts.get("inputLost", 0),
        )


async def _dispatch_waiting_consensus_sessions() -> None:
    if not _dev_worker_assignments_enabled():
        return
    from edgemint.consensus.config import current_config

    if not current_config().enabled:
        return
    from edgemint.dev import consensus_bridge

    await run_in_threadpool(consensus_bridge.dispatch_waiting_sessions)
    # The queue is in memory: put back the slots of sessions that were mid-collection.
    await run_in_threadpool(consensus_bridge.recover_pinned_assignments)


app = create_service_app("worker-registry", background=_expire_leases_forever)
enrollment = WorkerEnrollmentService()


@app.exception_handler(WorkerServiceError)
async def worker_service_error_handler(_: Request, exc: WorkerServiceError) -> JSONResponse:
    return JSONResponse(
        {
            "type": f"https://problems.edgemint.io/{exc.code.lower().replace('_', '-')}",
            "title": exc.title,
            "status": exc.status,
            "code": exc.code,
            **({"detail": exc.detail} if exc.detail else {}),
        },
        status_code=exc.status,
    )


@app.post("/auth/challenges", tags=["registration"], status_code=201)
async def create_device_challenge(
    request: Request,
    payload: CreateChallengeRequest,
    idempotency_key: str = Header(alias="Idempotency-Key"),
) -> JSONResponse:
    async with transaction(isolation="READ COMMITTED") as connection:
        body = await enrollment.create_device_challenge(
            connection,
            payload=payload,
            idempotency_key=idempotency_key,
        )
    response = JSONResponse(body.model_dump(mode="json"), status_code=201)
    response.headers["X-Request-Id"] = request_trace_id(request)
    return response


@app.post("/workers/register", tags=["registration"], status_code=201)
async def register_worker_device(
    request: Request,
    payload: DeviceRegistrationRequest,
    idempotency_key: str = Header(alias="Idempotency-Key"),
) -> JSONResponse:
    async with transaction(isolation="READ COMMITTED") as connection:
        body = await enrollment.register_worker_device(
            connection,
            payload=payload,
            idempotency_key=idempotency_key,
        )
    response = JSONResponse(body.model_dump(mode="json"), status_code=201)
    response.headers["X-Request-Id"] = request_trace_id(request)
    return response


@app.post("/sessions:refresh", tags=["registration"])
async def refresh_worker_session(
    request: Request,
    payload: RefreshSessionRequest,
    idempotency_key: str = Header(alias="Idempotency-Key"),
) -> JSONResponse:
    async with transaction(isolation="READ COMMITTED") as connection:
        body = await enrollment.refresh_worker_session(
            connection,
            payload=payload,
            idempotency_key=idempotency_key,
        )
    response = JSONResponse(body.model_dump(mode="json"), status_code=200)
    response.headers["X-Request-Id"] = request_trace_id(request)
    return response


@app.post("/workers/{worker_id}/benchmark", tags=["registration"])
async def submit_benchmark(
    request: Request,
    worker_id: str,
    payload: SubmitBenchmarkRequest,
    token: WorkerBearerToken,
    idempotency_key: str = Header(alias="Idempotency-Key"),
) -> JSONResponse:
    async with transaction(isolation="READ COMMITTED") as connection:
        body = await enrollment.submit_benchmark_for_session(
            connection,
            session_token=token,
            worker_public_id=worker_id,
            payload=payload,
            idempotency_key=idempotency_key,
            request_id=request_trace_id(request),
        )
    response = JSONResponse(body.model_dump(mode="json"), status_code=200)
    response.headers["X-Request-Id"] = request_trace_id(request)
    return response


@app.get("/workers/{worker_id}/calibration", tags=["registration"])
async def get_worker_calibration(
    request: Request,
    worker_id: str,
    token: WorkerBearerToken,
) -> JSONResponse:
    async with transaction(isolation="READ COMMITTED") as connection:
        body = await enrollment.get_worker_calibration(
            connection,
            session_token=token,
            worker_public_id=worker_id,
        )
    response = JSONResponse(body.model_dump(mode="json"), status_code=200)
    response.headers["X-Request-Id"] = request_trace_id(request)
    return response


@app.get("/policy/resource-contribution", tags=["policy"])
async def get_resource_contribution_policy(request: Request) -> JSONResponse:
    body = build_contribution_policy_view()
    response = JSONResponse(body.model_dump(mode="json"), status_code=200)
    response.headers["X-Request-Id"] = request_trace_id(request)
    return response


@app.post("/workers/{worker_id}/heartbeat", tags=["health"])
async def send_heartbeat(
    request: Request,
    worker_id: str,
    payload: HeartbeatRequest,
    token: WorkerBearerToken,
    idempotency_key: str = Header(alias="Idempotency-Key"),
) -> JSONResponse:
    async with transaction(isolation="READ COMMITTED") as connection:
        body = await enrollment.send_heartbeat(
            connection,
            session_token=token,
            worker_public_id=worker_id,
            payload=payload,
            idempotency_key=idempotency_key,
            request_id=request_trace_id(request),
        )
    response = JSONResponse(body.model_dump(mode="json"), status_code=200)
    response.headers["X-Request-Id"] = request_trace_id(request)
    return response


@app.post("/workers/{worker_id}/logs:batch", tags=["health"], status_code=202)
async def upload_worker_app_events(
    request: Request,
    worker_id: str,
    payload: WorkerAppEventBatch,
    token: WorkerBearerToken,
    idempotency_key: str = Header(alias="Idempotency-Key"),
) -> JSONResponse:
    del idempotency_key  # each event carries clientEventId; replays are deduplicated per event
    async with transaction(isolation="READ COMMITTED") as connection:
        session = await resolve_worker_session(
            connection,
            access_token=token,
            expected_worker_public_id=worker_id,
        )
        body = await ingest_worker_app_events(connection, device_id=session.device_id, batch=payload)
    response = JSONResponse(body, status_code=202)
    response.headers["X-Request-Id"] = request_trace_id(request)
    return response


@app.get("/worker-preferences", tags=["preferences"])
async def get_worker_preferences(token: WorkerBearerToken) -> JSONResponse:
    async with transaction(isolation="READ COMMITTED") as connection:
        body = await enrollment.get_worker_preferences(connection, session_token=token)
    return JSONResponse(body.model_dump(mode="json"), status_code=200)


@app.put("/worker-preferences", tags=["preferences"])
async def replace_worker_preferences(
    request: Request,
    payload: ReplaceWorkerPreferencesRequest,
    token: WorkerBearerToken,
    idempotency_key: str = Header(alias="Idempotency-Key"),
) -> JSONResponse:
    async with transaction(isolation="READ COMMITTED") as connection:
        body = await enrollment.replace_worker_preferences(
            connection,
            session_token=token,
            payload=payload,
            idempotency_key=idempotency_key,
            request_id=request_trace_id(request),
        )
    response = JSONResponse(body.model_dump(mode="json"), status_code=200)
    response.headers["X-Request-Id"] = request_trace_id(request)
    return response


@app.post("/v1/worker/account-link", tags=["account"])
async def link_worker_account(request: Request, token: WorkerBearerToken) -> JSONResponse:
    """Link this phone to the app account signed in on it (worker bearer token + email session cookie)."""
    from edgemint.billing.app_fibon import account_balance, is_app_account, link_device
    from edgemint.building_blocks.settings import get_settings
    from edgemint.security.tokens import BrowserSessionStore

    raw_session = BrowserSessionStore.read_session_cookie(
        request.cookies, environment=get_settings().environment
    )
    async with transaction(isolation="READ COMMITTED") as connection:
        session = await resolve_worker_session(connection, access_token=token)
        if not raw_session:
            return _account_link_error(401, "APP_SESSION_REQUIRED", request)
        record = await BrowserSessionStore().load_by_token(connection, session_token=raw_session)
        if record is None or not record.is_active():
            return _account_link_error(401, "APP_SESSION_REQUIRED", request)
        if record.audience == "portal" or not await is_app_account(connection, record.principal_id):
            return _account_link_error(403, "ACCOUNT_AUDIENCE_MISMATCH", request)
        await link_device(
            connection, device_public_id=session.device_public_id, principal_id=record.principal_id
        )
        balance = await account_balance(connection, record.principal_id)
    response = JSONResponse({"deviceId": session.device_public_id, "account": balance}, status_code=200)
    response.headers["X-Request-Id"] = request_trace_id(request)
    return response


def _account_link_error(status: int, code: str, request: Request) -> JSONResponse:
    response = JSONResponse({"code": code, "detail": code}, status_code=status)
    response.headers["X-Request-Id"] = request_trace_id(request)
    return response


def _worker_app_release_error(exc: WorkerAppReleaseError) -> JSONResponse:
    return JSONResponse({"code": exc.code, "detail": exc.detail}, status_code=exc.status)


@app.get("/worker-app/release", tags=["app-release"])
async def get_worker_app_release() -> JSONResponse:
    """Public catalog for the installed worker. Unset releases stay hidden."""
    from edgemint.building_blocks.settings import get_settings

    try:
        catalog = await asyncio.to_thread(resolve_worker_updates, get_settings())
    except WorkerAppReleaseError as exc:
        return _worker_app_release_error(exc)
    return JSONResponse(catalog.public_view(), status_code=200)


@app.get("/worker-app/release/apk", tags=["app-release"])
async def download_worker_app_release() -> Response:
    from edgemint.building_blocks.settings import get_settings

    try:
        release = await asyncio.to_thread(resolve_worker_app_release, get_settings())
    except WorkerAppReleaseError as exc:
        return _worker_app_release_error(exc)
    return FileResponse(
        path=release.apk_path,
        media_type="application/vnd.android.package-archive",
        filename="FibonAi.apk",
    )


def _dev_worker_assignments_enabled() -> bool:
    from edgemint.building_blocks.settings import get_settings

    return get_settings().environment in {"development", "test"}


if not _dev_worker_assignments_enabled():
    import base64

    from edgemint.workers.assignments import (
        AssignmentCommandService,
        AssignmentCredentialBootstrapService,
    )
    from edgemint.workers.assignment_inputs import AssignmentInputService
    from pydantic import BaseModel, Field

    assignment_bootstrap = AssignmentCredentialBootstrapService()
    assignment_commands = AssignmentCommandService()
    assignment_inputs = AssignmentInputService()

    class StartAssignmentRequest(BaseModel):
        leaseToken: str = Field(min_length=16, max_length=512)
        fenceToken: int = Field(ge=1)

    class RenewAssignmentRequest(StartAssignmentRequest):
        sequence: int = Field(ge=1)

    class CompleteAssignmentRequest(StartAssignmentRequest):
        resultSha256: str = Field(pattern=r"^[a-f0-9]{64}$")
        outputArtifactId: str = Field(min_length=1, max_length=128)
        outputInline: str = Field(min_length=1, max_length=2 * 1024 * 1024)
        signature: str = Field(min_length=16, max_length=512)
        metrics: dict = Field(default_factory=dict)

    class ProgressAssignmentRequest(StartAssignmentRequest):
        sequence: int = Field(ge=1)
        stage: str = Field(min_length=1, max_length=128)
        progressBps: int = Field(ge=0, le=10_000)
        metrics: dict | None = None

    class CheckpointAssignmentRequest(StartAssignmentRequest):
        sequence: int = Field(ge=1)
        modelVersionId: str = Field(min_length=1, max_length=128)
        inputSha256: str = Field(pattern=r"^[a-f0-9]{64}$")
        checkpointSha256: str = Field(pattern=r"^[a-f0-9]{64}$")
        encryptedBlobRef: str = Field(min_length=1, max_length=512)
        chunkIndex: int | None = Field(default=None, ge=0)

    class FailAssignmentRequest(StartAssignmentRequest):
        errorCode: str = Field(min_length=1, max_length=64)
        retryable: bool
        diagnostics: dict | None = None

    class ConfirmPhysicalStopRequest(StartAssignmentRequest):
        proof: str = Field(min_length=8, max_length=512)
        reason: str = Field(default="worker_stop_confirmed", min_length=1, max_length=128)

    class AssignmentOutputRequest(BaseModel):
        resultText: str = Field(min_length=1)
        metrics: dict = Field(default_factory=dict)
        resultFileBase64: str | None = None
        resultFileName: str | None = None
        resultMimeType: str | None = None

    @app.get("/assignments/{assignment_id}/input-manifest", tags=["assignments"])
    async def assignment_input_manifest(
        assignment_id: str,
        token: WorkerBearerToken,
        taskType: str | None = None,
    ) -> JSONResponse:
        async with transaction(isolation="READ COMMITTED") as connection:
            body = await assignment_inputs.input_manifest(
                connection,
                access_token=token,
                assignment_id=assignment_id,
                task_type_hint=taskType,
            )
        response = JSONResponse(body, status_code=200)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/assignments/{assignment_id}/input/content", tags=["assignments"])
    async def assignment_input_content(
        assignment_id: str,
        token: WorkerBearerToken,
    ) -> Response:
        async with transaction(isolation="READ COMMITTED") as connection:
            payload, mime, file_name = await assignment_inputs.input_content(
                connection,
                access_token=token,
                assignment_id=assignment_id,
            )
        return Response(
            content=payload,
            media_type=mime,
            headers={"Content-Disposition": f'inline; filename="{file_name}"'},
        )

    @app.post("/assignments/{assignment_id}/output", tags=["assignments"], status_code=201)
    async def assignment_output_upload(
        assignment_id: str,
        payload: AssignmentOutputRequest,
        token: WorkerBearerToken,
    ) -> JSONResponse:
        result_file_bytes = None
        if payload.resultFileBase64:
            try:
                result_file_bytes = base64.b64decode(payload.resultFileBase64)
            except ValueError as exc:
                from fastapi import HTTPException

                raise HTTPException(status_code=422, detail="RESULT_FILE_INVALID_BASE64") from exc
        async with transaction(isolation="READ COMMITTED") as connection:
            body = await assignment_inputs.record_output(
                connection,
                access_token=token,
                assignment_id=assignment_id,
                result_text=payload.resultText,
                metrics=payload.metrics,
                result_file_bytes=result_file_bytes,
                result_file_name=payload.resultFileName,
                result_mime_type=payload.resultMimeType,
            )
        return JSONResponse(body, status_code=201)

    @app.get("/assignments:inboxBootstrap", tags=["assignments"])
    async def assignment_inbox_bootstrap(token: WorkerBearerToken) -> JSONResponse:
        async with transaction(isolation="READ COMMITTED") as connection:
            body = await assignment_bootstrap.inbox_bootstrap(connection, access_token=token)
        response = JSONResponse(body, status_code=200)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/assignments:next", tags=["assignments"])
    async def next_automatic_assignment(token: WorkerBearerToken) -> JSONResponse:
        async with transaction(isolation="READ COMMITTED") as connection:
            assignment = await assignment_bootstrap.next_assignment(
                connection,
                access_token=token,
            )
        if assignment is None:
            return Response(status_code=204)
        response = JSONResponse(assignment, status_code=200)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
        return response

    @app.post("/assignments/{assignment_id}:started", tags=["assignments"])
    async def start_automatic_assignment(
        assignment_id: str,
        payload: StartAssignmentRequest,
        token: WorkerBearerToken,
        idempotency_key: str = Header(alias="Idempotency-Key"),
    ) -> JSONResponse:
        _ = idempotency_key
        async with transaction(isolation="SERIALIZABLE") as connection:
            receipt = await assignment_commands.start(
                connection,
                access_token=token,
                assignment_id=assignment_id,
                lease_token=payload.leaseToken,
                fence_token=payload.fenceToken,
            )
        return JSONResponse(receipt, status_code=200)

    @app.post("/assignments/{assignment_id}:renew", tags=["assignments"])
    async def renew_automatic_assignment(
        assignment_id: str,
        payload: RenewAssignmentRequest,
        token: WorkerBearerToken,
        idempotency_key: str = Header(alias="Idempotency-Key"),
    ) -> JSONResponse:
        _ = idempotency_key
        async with transaction(isolation="SERIALIZABLE") as connection:
            receipt = await assignment_commands.renew(
                connection,
                access_token=token,
                assignment_id=assignment_id,
                lease_token=payload.leaseToken,
                fence_token=payload.fenceToken,
                sequence=payload.sequence,
            )
        return JSONResponse(receipt, status_code=200)

    @app.post("/assignments/{assignment_id}:complete", tags=["assignments"], status_code=202)
    async def complete_automatic_assignment(
        assignment_id: str,
        payload: CompleteAssignmentRequest,
        token: WorkerBearerToken,
        idempotency_key: str = Header(alias="Idempotency-Key"),
    ) -> JSONResponse:
        _ = idempotency_key
        async with transaction(isolation="SERIALIZABLE") as connection:
            receipt = await assignment_commands.complete(
                connection,
                access_token=token,
                assignment_id=assignment_id,
                lease_token=payload.leaseToken,
                fence_token=payload.fenceToken,
                result_sha256=payload.resultSha256,
                output_artifact_id=payload.outputArtifactId,
                output_inline=payload.outputInline,
                signature=payload.signature,
                metrics=payload.metrics,
            )
        return JSONResponse(receipt, status_code=202)

    @app.post("/assignments/{assignment_id}:progress", tags=["assignments"])
    async def progress_automatic_assignment(
        assignment_id: str,
        payload: ProgressAssignmentRequest,
        token: WorkerBearerToken,
        idempotency_key: str = Header(alias="Idempotency-Key"),
    ) -> JSONResponse:
        _ = idempotency_key
        async with transaction(isolation="SERIALIZABLE") as connection:
            receipt = await assignment_commands.progress(
                connection,
                access_token=token,
                assignment_id=assignment_id,
                lease_token=payload.leaseToken,
                fence_token=payload.fenceToken,
                sequence=payload.sequence,
                stage=payload.stage,
                progress_bps=payload.progressBps,
                metrics=payload.metrics,
            )
        return JSONResponse(receipt, status_code=200)

    @app.post("/assignments/{assignment_id}:checkpoint", tags=["assignments"])
    async def checkpoint_automatic_assignment(
        assignment_id: str,
        payload: CheckpointAssignmentRequest,
        token: WorkerBearerToken,
        idempotency_key: str = Header(alias="Idempotency-Key"),
    ) -> JSONResponse:
        _ = idempotency_key
        async with transaction(isolation="SERIALIZABLE") as connection:
            receipt = await assignment_commands.checkpoint(
                connection,
                access_token=token,
                assignment_id=assignment_id,
                lease_token=payload.leaseToken,
                fence_token=payload.fenceToken,
                sequence=payload.sequence,
                model_version_id=payload.modelVersionId,
                input_sha256=payload.inputSha256,
                checkpoint_sha256=payload.checkpointSha256,
                encrypted_blob_ref=payload.encryptedBlobRef,
                chunk_index=payload.chunkIndex,
            )
        return JSONResponse(receipt, status_code=200)

    @app.post("/assignments/{assignment_id}:fail", tags=["assignments"], status_code=202)
    async def fail_automatic_assignment(
        assignment_id: str,
        payload: FailAssignmentRequest,
        token: WorkerBearerToken,
        idempotency_key: str = Header(alias="Idempotency-Key"),
    ) -> JSONResponse:
        _ = idempotency_key
        async with transaction(isolation="SERIALIZABLE") as connection:
            receipt = await assignment_commands.fail(
                connection,
                access_token=token,
                assignment_id=assignment_id,
                lease_token=payload.leaseToken,
                fence_token=payload.fenceToken,
                error_code=payload.errorCode,
                retryable=payload.retryable,
                diagnostics=payload.diagnostics,
            )
        _log.warning(
            "assignment failed assignment_id=%s error_code=%s retryable=%s execution_time_ms=%s",
            assignment_id,
            payload.errorCode,
            payload.retryable,
            _execution_time_ms(payload.diagnostics),
        )
        return JSONResponse(receipt, status_code=202)

    @app.post("/assignments/{assignment_id}:confirmStop", tags=["assignments"], status_code=200)
    async def confirm_assignment_physical_stop(
        assignment_id: str,
        payload: ConfirmPhysicalStopRequest,
        token: WorkerBearerToken,
        idempotency_key: str = Header(alias="Idempotency-Key"),
    ) -> JSONResponse:
        _ = idempotency_key
        async with transaction(isolation="SERIALIZABLE") as connection:
            receipt = await assignment_commands.confirm_physical_stop(
                connection,
                access_token=token,
                assignment_id=assignment_id,
                lease_token=payload.leaseToken,
                fence_token=payload.fenceToken,
                proof=payload.proof,
                reason=payload.reason,
            )
        return JSONResponse(receipt, status_code=200)


if _dev_worker_assignments_enabled():
    from edgemint.dev import worker_assignments as dev_worker_assignments
    from pydantic import BaseModel

    _API_GATEWAY = os.environ.get("EDGEMINT_API_GATEWAY_URL", "http://api-gateway:8080").rstrip("/")

    async def _sync_portal_tasks_to_worker_queue() -> dict[str, int] | None:
        try:
            async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
                response = await client.post(f"{_API_GATEWAY}/internal/dev/sync-worker-queue")
            if response.status_code < 300:
                try:
                    body = response.json()
                except ValueError:
                    return None
                return {k: int(v) for k, v in body.items() if isinstance(v, int) and not isinstance(v, bool)}
            if response.status_code >= 300:
                _rlog(
                    "warn",
                    "registry.sync_queue_rejected",
                    "api-gateway refused the queue sync",
                    outcome="failure",
                    statusCode=response.status_code,
                    throttle_seconds=60,
                )
        except httpx.HTTPError as exc:
            _rlog(
                "warn",
                "registry.sync_queue_unreachable",
                "api-gateway not reachable for the queue sync",
                outcome="failure",
                exc=exc,
                throttle_seconds=60,
            )
        return None

    class DevEnqueueAssignmentRequest(BaseModel):
        taskId: str
        taskType: str

    @app.post("/internal/dev/assignments", tags=["dev-assignments"], status_code=201)
    async def dev_enqueue_assignment(
        payload: DevEnqueueAssignmentRequest = Body(),
    ) -> JSONResponse:
        assignment = dev_worker_assignments.enqueue_dev_assignment(
            task_id=payload.taskId,
            task_type=payload.taskType,
        )
        return JSONResponse(assignment, status_code=201)

    @app.post("/internal/dev/consensus/sessions/{session_id}/dispatch", tags=["dev-assignments"])
    async def dev_dispatch_consensus_session(session_id: str) -> JSONResponse:
        from edgemint.consensus.errors import ConsensusError
        from edgemint.dev import consensus_bridge

        try:
            result = await run_in_threadpool(consensus_bridge.dispatch, session_id)
        except ConsensusError as exc:
            _rlog(
                "warn",
                "registry.dispatch_deferred",
                "dispatch request deferred",
                outcome="failure",
                session_id=session_id,
                error_code=exc.code,
            )
            return JSONResponse({"status": "dispatch_deferred", "code": exc.code}, status_code=409)
        return JSONResponse(result, status_code=200)

    @app.get("/internal/dev/assignments", tags=["dev-assignments"])
    async def dev_list_assignments() -> JSONResponse:
        return JSONResponse(
            dev_worker_assignments.dev_assignment_state(),
            status_code=200,
        )

    @app.post(
        "/internal/dev/clear-exclusive-device-pin",
        tags=["dev-assignments"],
        status_code=204,
    )
    async def dev_clear_exclusive_device_pin() -> Response:
        dev_worker_assignments.clear_runtime_exclusive_device_pin()
        return Response(status_code=204)

    @app.delete(
        "/internal/dev/assignments/{assignment_id}",
        tags=["dev-assignments"],
        status_code=204,
    )
    async def dev_cancel_assignment(assignment_id: str) -> Response:
        dev_worker_assignments.cancel_dev_assignment(assignment_id)
        return Response(status_code=204)

    @app.get(
        "/assignments/{assignment_id}/cancellation",
        tags=["dev-assignments"],
    )
    async def dev_assignment_cancellation(
        assignment_id: str,
        token: WorkerBearerToken,
    ) -> JSONResponse:
        if not token:
            return JSONResponse(
                {"assignmentId": assignment_id, "cancelled": False},
                status_code=200,
            )
        return JSONResponse(
            {
                "assignmentId": assignment_id,
                "cancelled": dev_worker_assignments.is_assignment_cancelled(assignment_id),
            },
            status_code=200,
        )

    async def _ensure_task_input(task_id: str, task_type: str) -> None:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                response = await client.post(
                    f"{_API_GATEWAY}/internal/dev/tasks/{task_id}/ensure-input",
                    json={"taskType": task_type},
                )
            if response.status_code >= 300:
                _rlog(
                    "warn",
                    "registry.ensure_input_rejected",
                    "api-gateway refused to register the task input",
                    outcome="failure",
                    task_id=task_id,
                    statusCode=response.status_code,
                )
        except httpx.HTTPError as exc:
            _rlog(
                "warn",
                "registry.ensure_input_unreachable",
                "could not register the task input at api-gateway",
                outcome="failure",
                task_id=task_id,
                exc=exc,
            )

    @app.get("/assignments:inboxBootstrap", tags=["dev-assignments"])
    async def dev_assignment_inbox_bootstrap(token: WorkerBearerToken) -> JSONResponse:
        from edgemint.workers.sessions import resolve_worker_session

        async with transaction(isolation="READ COMMITTED") as connection:
            session = await resolve_worker_session(connection, access_token=token)
        response = JSONResponse(
            {
                "workerDeviceId": str(session.device_id),
                "deliveries": [],
            },
            status_code=200,
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/assignments:next", tags=["dev-assignments"])
    async def dev_next_assignment(
        token: WorkerBearerToken,
        claim_assignments: str | None = Header(
            default=None,
            alias="X-EdgeMint-Dev-Claim-Assignments",
        ),
    ) -> JSONResponse:
        from edgemint.workers.sessions import resolve_worker_session

        device_public_id: str | None = None
        try:
            async with transaction(isolation="READ COMMITTED") as connection:
                session = await resolve_worker_session(connection, access_token=token)
            device_public_id = session.device_public_id
        except Exception as exc:
            _rlog(
                "warn",
                "registry.poll_session_unresolved",
                "assignment poll without a resolvable worker session; the device is treated as unknown",
                outcome="failure",
                exc=exc,
                throttle_seconds=60,
            )

        claim_exclusive = claim_assignments == "1"
        assignment = dev_worker_assignments.claim_next_assignment(
            device_public_id=device_public_id,
            claim_exclusive=claim_exclusive,
        )
        if assignment is None:
            await _sync_portal_tasks_to_worker_queue()
            assignment = dev_worker_assignments.claim_next_assignment(
                device_public_id=device_public_id,
                claim_exclusive=claim_exclusive,
            )
        if assignment is None:
            return Response(status_code=204)
        task_id = assignment.get("taskId") or assignment["assignmentId"]
        await _ensure_task_input(task_id, assignment["taskType"])
        await _notify_portal_task_running(task_id)
        return JSONResponse(assignment, status_code=200)

    @app.post("/assignments/{assignment_id}:started", tags=["dev-assignments"])
    async def dev_assignment_started(
        assignment_id: str,
        token: WorkerBearerToken,
        idempotency_key: str = Header(alias="Idempotency-Key"),
    ) -> JSONResponse:
        _ = (token, idempotency_key)
        await _notify_portal_task_running(dev_worker_assignments.task_id_for_assignment(assignment_id))
        dev_worker_assignments.mark_started(assignment_id)
        return JSONResponse(
            dev_worker_assignments.command_receipt("devAssignmentStarted"),
            status_code=200,
        )

    @app.post("/assignments/{assignment_id}:progress", tags=["dev-assignments"])
    async def dev_assignment_progress(
        assignment_id: str,
        token: WorkerBearerToken,
        idempotency_key: str = Header(alias="Idempotency-Key"),
    ) -> JSONResponse:
        _ = (assignment_id, token, idempotency_key)
        return JSONResponse(
            dev_worker_assignments.command_receipt("devAssignmentProgress"),
            status_code=200,
        )

    @app.post("/assignments/{assignment_id}:checkpoint", tags=["dev-assignments"])
    async def dev_assignment_checkpoint(
        assignment_id: str,
        token: WorkerBearerToken,
        idempotency_key: str = Header(alias="Idempotency-Key"),
    ) -> JSONResponse:
        _ = (assignment_id, token, idempotency_key)
        return JSONResponse(
            dev_worker_assignments.command_receipt("devAssignmentCheckpoint"),
            status_code=200,
        )

    @app.post("/assignments/{assignment_id}:complete", tags=["dev-assignments"])
    async def dev_assignment_complete(
        assignment_id: str,
        token: WorkerBearerToken,
        idempotency_key: str = Header(alias="Idempotency-Key"),
    ) -> JSONResponse:
        _ = (token, idempotency_key)
        dev_worker_assignments.mark_completed(assignment_id)
        _rlog("info", "registry.assignment_complete", "phone reported the assignment complete", assignment_id=assignment_id)
        return JSONResponse(
            dev_worker_assignments.command_receipt("devAssignmentComplete"),
            status_code=200,
        )

    @app.post("/assignments/{assignment_id}:confirmStop", tags=["dev-assignments"])
    async def dev_assignment_confirm_stop(
        assignment_id: str,
        token: WorkerBearerToken,
        idempotency_key: str = Header(alias="Idempotency-Key"),
    ) -> JSONResponse:
        _ = (assignment_id, token, idempotency_key)
        return JSONResponse(
            dev_worker_assignments.command_receipt("devAssignmentConfirmStop"),
            status_code=200,
        )

    @app.post("/assignments/{assignment_id}:abandon", tags=["dev-assignments"])
    async def dev_assignment_abandon(
        assignment_id: str,
        token: WorkerBearerToken,
        idempotency_key: str = Header(alias="Idempotency-Key"),
    ) -> JSONResponse:
        _ = (assignment_id, token, idempotency_key)
        return JSONResponse(
            dev_worker_assignments.command_receipt("devAssignmentAbandon"),
            status_code=200,
        )

    class DevFailAssignmentRequest(BaseModel):
        errorCode: str = "WORKER_EXECUTION_FAILED"
        retryable: bool = True
        diagnostics: dict | None = None

    async def _notify_portal_task_running(task_id: str) -> None:
        """Tell api-gateway to show this task as running. Portal state lives there."""
        try:
            async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
                response = await client.post(
                    f"{_API_GATEWAY}/internal/dev/tasks/{task_id}/running",
                )
                if response.status_code < 300:
                    return
                _rlog(
                    "warn",
                    "registry.running_notify_rejected",
                    "api-gateway refused the running notification; marking locally",
                    outcome="failure",
                    task_id=task_id,
                    statusCode=response.status_code,
                )
        except httpx.HTTPError as exc:
            _rlog(
                "warn",
                "registry.running_notify_unreachable",
                "api-gateway unreachable for the running notification; marking locally",
                outcome="failure",
                task_id=task_id,
                exc=exc,
            )
        from edgemint.dev import fixtures

        fixtures.mark_dev_task_running(task_id)

    async def _notify_portal_task_failed(task_id: str, error_code: str) -> None:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                response = await client.post(
                    f"{_API_GATEWAY}/internal/dev/tasks/{task_id}/fail",
                    json={"errorCode": error_code, "detail": error_code},
                )
                if response.status_code < 300:
                    return
                _log.warning(
                    "portal task fail notify rejected task_id=%s error_code=%s status=%s",
                    task_id,
                    error_code,
                    response.status_code,
                )
                _rlog(
                    "error",
                    "registry.fail_notify_rejected",
                    "api-gateway refused the task failure notification",
                    outcome="failure",
                    task_id=task_id,
                    error_code=error_code,
                    statusCode=response.status_code,
                )
        except httpx.HTTPError as exc:
            _log.warning(
                "portal task fail notify failed task_id=%s error_code=%s error=%s",
                task_id,
                error_code,
                type(exc).__name__,
            )
            _rlog(
                "error",
                "registry.fail_notify_unreachable",
                "api-gateway unreachable for the task failure notification",
                outcome="failure",
                task_id=task_id,
                error_code=error_code,
                exc=exc,
            )
        from edgemint.dev import fixtures

        fixtures.reject_dev_task_output(
            task_id,
            reason_code=error_code,
            reason_detail=error_code,
        )

    async def _forward_consensus_failure(
        assignment_id: str, device_public_id: str | None, error_code: str
    ) -> None:
        """Record a slot failure. Only the pinned device may fail its own slot; no replacement is queued."""
        from datetime import timedelta

        from edgemint.security import assignment_capability

        pinned = dev_worker_assignments.pinned_device_for(assignment_id)
        dev_worker_assignments.mark_completed(assignment_id)
        if not device_public_id or device_public_id != pinned:
            _log.warning("consensus failure ignored assignment_id=%s reason=device_mismatch", assignment_id)
            _rlog(
                "warn",
                "registry.consensus_failure_ignored",
                "worker failure for a slot pinned to a different device was ignored",
                outcome="failure",
                assignment_id=assignment_id,
                device_public_id=device_public_id,
                error_code=error_code,
                pinnedDevice=pinned,
            )
            return
        token = assignment_capability.mint(
            assignment_id=assignment_id,
            task_id=dev_worker_assignments.task_id_for_assignment(assignment_id),
            device_public_id=device_public_id,
            ttl=timedelta(minutes=5),
        )
        try:
            async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
                await client.post(
                    f"{_API_GATEWAY}/internal/dev/consensus/assignments/{assignment_id}/fail",
                    json={"assignmentToken": token, "errorCode": error_code},
                )
        except httpx.HTTPError as exc:
            _log.warning(
                "consensus failure forward failed assignment_id=%s error=%s", assignment_id, type(exc).__name__
            )
            _rlog(
                "error",
                "registry.consensus_failure_forward_failed",
                "could not forward a worker failure to api-gateway; the response deadline will time it out",
                outcome="failure",
                assignment_id=assignment_id,
                device_public_id=device_public_id,
                error_code=error_code,
                exc=exc,
            )

    @app.post("/assignments/{assignment_id}:fail", tags=["dev-assignments"])
    async def dev_assignment_fail(
        assignment_id: str,
        token: WorkerBearerToken,
        payload: DevFailAssignmentRequest,
        idempotency_key: str = Header(alias="Idempotency-Key"),
    ) -> JSONResponse:
        _ = idempotency_key
        from edgemint.workers.sessions import resolve_worker_session

        device_public_id: str | None = None
        try:
            async with transaction(isolation="READ COMMITTED") as connection:
                session = await resolve_worker_session(connection, access_token=token)
            device_public_id = session.device_public_id
        except Exception:
            device_public_id = None

        if dev_worker_assignments.is_consensus_assignment(assignment_id):
            await _forward_consensus_failure(assignment_id, device_public_id, payload.errorCode)
            return JSONResponse(
                dev_worker_assignments.command_receipt("devAssignmentFail"),
                status_code=202,
            )
        task_id = assignment_id
        terminal = dev_worker_assignments.record_worker_failure(
            task_id=task_id,
            device_id=device_public_id,
            error_code=payload.errorCode,
        )
        _log.warning(
            "dev assignment failed assignment_id=%s error_code=%s retryable=%s "
            "device_id=%s terminal=%s execution_time_ms=%s",
            assignment_id,
            payload.errorCode,
            payload.retryable,
            device_public_id,
            terminal,
            _execution_time_ms(payload.diagnostics),
        )
        if terminal:
            await _notify_portal_task_failed(task_id, payload.errorCode)
        return JSONResponse(
            dev_worker_assignments.command_receipt("devAssignmentFail"),
            status_code=202,
        )

    @app.get("/v1/dev/worker/devices/{device_id}/fibonai", tags=["dev-assignments"])
    async def dev_worker_fibonai_balance(device_id: str) -> JSONResponse:
        from edgemint.dev.fibonai_credits import balance_for_device

        balance = await balance_for_device(device_id)
        if balance is None:
            return JSONResponse({"detail": "DEVICE_NOT_FOUND"}, status_code=404)
        return JSONResponse(balance, status_code=200)
