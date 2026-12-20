from __future__ import annotations

from collections import Counter
from datetime import timedelta
from typing import Annotated, Any
from uuid import UUID

from fastapi import Body, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictInt

from edgemint.building_blocks.app import create_service_app
from edgemint.building_blocks.database import transaction
from edgemint.building_blocks.settings import get_settings
from edgemint.dev.fibonai_credits import credits_by_task, sum_credited_points
from edgemint.operations.admin_handoff import consume_admin_handoff, redeem_admin_handoff
from edgemint.operations.auth import (
    CSRF_HEADER,
    OPERATOR_SESSION_TTL,
    OperatorSession,
    cookie_name,
    dev_login_enabled,
    issue_operator_session,
    require_operator,
)
from edgemint.operations.consensus_logs import (
    ConsensusLogQuery,
    list_consensus_events,
    summarize_consensus_events,
)
from edgemint.operations.consensus_experiment_proxy import call_experiment
from edgemint.operations.errors import OperationsServiceError, operations_error
from edgemint.operations.policy import ROLE_PERMISSIONS
from edgemint.operations.portal_admin import (
    delete_admin_email,
    list_admin_entries,
    normalize_admin_email,
    portal_email_for_principal,
    resolve_admin_role,
    upsert_admin_email,
)
from edgemint.operations.service import OperationsService
from edgemint.operations.task_monitor import (
    TaskMonitorUnavailable,
    TaskNotFound,
    build_task_monitor,
    cancel_monitored_task,
    device_ids_in,
    fetch_dev_sources,
    load_devices,
    with_tokens_given,
)
from edgemint.operations.worker_device_overview import (
    list_worker_device_overview,
    worker_has_current_app,
)
from edgemint.security.account_audience import APP_AUDIENCE
from edgemint.security.tokens import BrowserSessionStore
from edgemint.workers.app_events import (
    WorkerAppEventQuery,
    list_worker_app_events,
    summarize_worker_app_events,
)
from edgemint.workers.app_release import WorkerAppReleaseError, resolve_worker_app_release

app = create_service_app("operations")
operations_service = OperationsService()

Operator = Annotated[OperatorSession, Depends(require_operator)]


class DevLoginRequest(BaseModel):
    operatorId: str = "op_dev_1"
    role: str = "operator.approver"


class OperatorActionRequest(BaseModel):
    action: str
    resourceId: str
    reasonCode: str
    ticketId: str
    expectedVersion: int | None = None


class BreakGlassRequest(BaseModel):
    reasonCode: str
    ticketId: str


class ExportRequest(BaseModel):
    view: str


class AdminEmailRequest(BaseModel):
    email: str
    role: str = "operator.approver"


class HandoffLoginRequest(BaseModel):
    handoffCode: str


@app.exception_handler(OperationsServiceError)
async def operations_service_error_handler(_: Request, exc: OperationsServiceError) -> JSONResponse:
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


def _session_body(session: OperatorSession) -> dict[str, object]:
    return {
        "operatorId": session.operator_id,
        "role": session.role,
        "mfaVerified": session.mfa_verified,
        "permissions": sorted(session.permissions),
        "expiresAt": session.expires_at.isoformat(),
    }


def _session_response(session: OperatorSession, status_code: int = 200) -> JSONResponse:
    response = JSONResponse(_session_body(session), status_code=status_code)
    response.headers[CSRF_HEADER] = session.csrf_token
    return response


@app.post("/internal/operations/session:dev-login", tags=["operations-auth"])
async def dev_login(payload: DevLoginRequest) -> JSONResponse:
    settings = get_settings()
    if not dev_login_enabled(settings):
        raise operations_error("DEV_LOGIN_DISABLED")
    token, session = issue_operator_session(
        operator_id=payload.operatorId,
        role=payload.role,
        mfa_verified=True,
        settings=settings,
    )
    return _signed_in_response(token, session)


@app.post("/internal/operations/session:portal", tags=["operations-auth"])
async def portal_login(request: Request) -> JSONResponse:
    settings = get_settings()
    if not dev_login_enabled(settings):
        raise operations_error("DEV_LOGIN_DISABLED")
    portal_token = BrowserSessionStore.read_session_cookie(
        request.cookies, environment=settings.environment
    )
    if not portal_token:
        raise operations_error("PORTAL_SESSION_REQUIRED")
    async with transaction(isolation="READ COMMITTED") as connection:
        record = await BrowserSessionStore().load_by_token(connection, session_token=portal_token)
        if record is None or not record.is_active():
            raise operations_error("PORTAL_SESSION_REQUIRED")
        if record.audience == APP_AUDIENCE:
            raise operations_error("AUTH_SCOPE_REQUIRED", detail="app accounts cannot open the admin panel")
        email = await portal_email_for_principal(connection, record.principal_id)
        role = await resolve_admin_role(connection, settings, email)
    if email is None or role is None:
        raise operations_error("AUTH_SCOPE_REQUIRED", detail="portal account is not an operations admin")
    token, session = issue_operator_session(
        operator_id=email,
        role=role,
        mfa_verified=True,
        settings=settings,
        admin_bound=True,
    )
    return _signed_in_response(token, session)


@app.post("/internal/operations/session:handoff", tags=["operations-auth"])
async def handoff_login(payload: HandoffLoginRequest) -> JSONResponse:
    settings = get_settings()
    if not dev_login_enabled(settings):
        raise operations_error("DEV_LOGIN_DISABLED")
    try:
        handoff = redeem_admin_handoff(payload.handoffCode.strip(), settings=settings)
    except ValueError:
        raise operations_error("HANDOFF_INVALID") from None
    async with transaction(isolation="READ COMMITTED") as connection:
        if not await consume_admin_handoff(connection, handoff):
            raise operations_error("HANDOFF_INVALID")
    token, session = issue_operator_session(
        operator_id=handoff.email,
        role=handoff.role,
        mfa_verified=True,
        settings=settings,
        admin_bound=True,
    )
    return _signed_in_response(token, session)


def _signed_in_response(token: str, session: OperatorSession) -> JSONResponse:
    settings = get_settings()
    response = _session_response(session, status_code=201)
    response.set_cookie(
        cookie_name(settings),
        token,
        max_age=int(OPERATOR_SESSION_TTL.total_seconds()),
        httponly=True,
        secure=settings.environment not in {"development", "test"},
        samesite="strict",
        path="/",
    )
    return response


@app.get("/internal/operations/session:sso", tags=["operations-auth"])
async def sso_login() -> JSONResponse:
    raise operations_error("SSO_NOT_CONFIGURED")


@app.get("/internal/operations/session", tags=["operations-auth"])
async def current_session(operator: Operator) -> JSONResponse:
    return _session_response(operator)


@app.post("/internal/operations/session:logout", tags=["operations-auth"])
async def logout(_: Operator) -> JSONResponse:
    response = JSONResponse({"status": "signed_out"}, status_code=200)
    response.delete_cookie(cookie_name(get_settings()), path="/")
    return response


@app.get("/internal/operations/views/{view_name}", tags=["operations"])
async def search_view(view_name: str, operator: Operator) -> JSONResponse:
    operator.require("operations.read")
    items = operations_service.search(view=view_name)
    return JSONResponse({"items": items, "page": {"limit": 50, "hasMore": False}}, status_code=200)


@app.get("/internal/operations/admins", tags=["operations"])
async def list_admins(operator: Operator) -> JSONResponse:
    operator.require("operations.read")
    settings = get_settings()
    async with transaction(isolation="READ COMMITTED") as connection:
        items = await list_admin_entries(connection, settings)
    return JSONResponse(
        {"items": items, "roles": sorted(ROLE_PERMISSIONS.keys())},
        status_code=200,
    )


def _require_role_within(operator: OperatorSession, role: str | None) -> None:
    if role is None:
        return
    granted = ROLE_PERMISSIONS.get(role)
    if granted is None:
        raise operations_error("INPUT_SCHEMA_INVALID", detail="UNKNOWN_ROLE")
    if not granted <= operator.permissions:
        raise operations_error("AUTH_SCOPE_REQUIRED", detail=f"cannot manage role {role} above your own")


def _admin_email_or_invalid(email: str) -> str:
    try:
        return normalize_admin_email(email)
    except ValueError as exc:
        raise operations_error("INPUT_SCHEMA_INVALID", detail="INVALID_EMAIL") from exc


@app.post("/internal/operations/admins", tags=["operations"])
async def add_admin(payload: AdminEmailRequest, operator: Operator) -> JSONResponse:
    operator.require("operations.approve")
    _require_role_within(operator, payload.role)
    email = _admin_email_or_invalid(payload.email)
    settings = get_settings()
    try:
        async with transaction(isolation="READ COMMITTED") as connection:
            _require_role_within(operator, await resolve_admin_role(connection, settings, email))
            item = await upsert_admin_email(
                connection,
                email=email,
                role=payload.role,
                created_by=operator.operator_id,
            )
    except ValueError as exc:
        detail = str(exc)
        if detail == "INVALID_EMAIL" or detail == "UNKNOWN_ROLE":
            raise operations_error("INPUT_SCHEMA_INVALID", detail=detail) from exc
        raise
    operations_service.record_admin_change(
        operator_id=operator.operator_id, action=f"admin.grant:{payload.role}", email=email
    )
    return JSONResponse(item, status_code=201)


@app.delete("/internal/operations/admins/{email}", tags=["operations"])
async def remove_admin(email: str, operator: Operator) -> JSONResponse:
    operator.require("operations.approve")
    normalized = _admin_email_or_invalid(email)
    settings = get_settings()
    try:
        async with transaction(isolation="READ COMMITTED") as connection:
            _require_role_within(operator, await resolve_admin_role(connection, settings, normalized))
            removed = await delete_admin_email(
                connection,
                email=normalized,
                actor_id=operator.operator_id,
                settings=settings,
            )
    except ValueError as exc:
        detail = str(exc)
        if detail == "CANNOT_REMOVE_SELF":
            raise operations_error("ADMIN_SELF_REMOVE_DENIED") from exc
        if detail == "INVALID_EMAIL":
            raise operations_error("INPUT_SCHEMA_INVALID", detail=detail) from exc
        raise
    if not removed:
        raise operations_error("TENANT_RESOURCE_NOT_FOUND", detail="admin email not found")
    operations_service.record_admin_change(
        operator_id=operator.operator_id, action="admin.revoke", email=normalized
    )
    return JSONResponse({"status": "removed", "email": normalized}, status_code=200)


class FibonGrantRequest(BaseModel):
    amountFibon: StrictInt = Field(gt=0)
    reason: str = Field(min_length=1, max_length=500)


def _grant_idempotency_key(request: Request) -> str:
    raw = (request.headers.get("Idempotency-Key") or "").strip()
    if not 16 <= len(raw) <= 128:
        raise operations_error("IDEMPOTENCY_KEY_REQUIRED")
    return raw


def _grant_amount_atomic(amount_fibon: int) -> int:
    from edgemint.billing.platform_settings import current_settings, fibon_atomic_per_token

    amount_atomic = amount_fibon * fibon_atomic_per_token()
    limit = current_settings().max_grant_atomic
    if amount_atomic > limit:
        raise operations_error(
            "GRANT_LIMIT_EXCEEDED", detail=f"maximum grant is {limit // fibon_atomic_per_token()} FIBON"
        )
    return amount_atomic


def _grant_value_error(exc: ValueError) -> OperationsServiceError:
    if str(exc) == "IDEMPOTENCY_KEY_REUSED":
        return operations_error("IDEMPOTENCY_CONFLICT", detail="Idempotency-Key was used for another grant")
    return operations_error("INPUT_SCHEMA_INVALID", detail=str(exc))


@app.get("/internal/operations/portal-users", tags=["operations"])
async def portal_users(operator: Operator) -> JSONResponse:
    operator.require("operations.read")
    from edgemint.operations.fibon_admin import list_portal_users

    async with transaction(isolation="READ COMMITTED") as connection:
        items = await list_portal_users(connection)
    return JSONResponse({"items": items}, status_code=200)


@app.post("/internal/operations/portal-users/{workspace_id}/fibon-grants", tags=["operations"])
async def grant_portal_fibon(
    workspace_id: UUID, payload: FibonGrantRequest, request: Request, operator: Operator
) -> JSONResponse:
    operator.require("operations.approve")
    import asyncio
    from datetime import UTC, datetime

    from edgemint.billing.customer_fibon_store import fibon_store
    from edgemint.billing.platform_settings import current_settings
    from edgemint.operations.fibon_admin import portal_workspace_exists

    key = _grant_idempotency_key(request)
    amount_atomic = _grant_amount_atomic(payload.amountFibon)
    async with transaction(isolation="READ COMMITTED") as connection:
        if not await portal_workspace_exists(connection, workspace_id):
            raise operations_error("TENANT_RESOURCE_NOT_FOUND", detail="portal workspace not found")
    try:
        grant = await asyncio.to_thread(
            fibon_store().grant,
            workspace_id,
            amount_atomic=amount_atomic,
            reason=payload.reason,
            granted_by=operator.operator_id,
            idempotency_key=key,
            monthly_allowance=current_settings().monthly_free_fibon_atomic,
            now=datetime.now(tz=UTC),
        )
    except ValueError as exc:
        raise _grant_value_error(exc) from exc
    if grant.created:
        operations_service.record_admin_change(
            operator_id=operator.operator_id,
            action=f"fibon.grant.portal:{amount_atomic}",
            email=str(workspace_id),
        )
    return JSONResponse(
        {
            "id": grant.id,
            "workspaceId": str(workspace_id),
            "amountAtomic": amount_atomic,
            "created": grant.created,
        },
        status_code=201 if grant.created else 200,
    )


@app.get("/internal/operations/app-accounts", tags=["operations"])
async def app_accounts(operator: Operator) -> JSONResponse:
    operator.require("operations.read")
    from edgemint.billing.app_fibon import list_app_accounts

    async with transaction(isolation="READ COMMITTED") as connection:
        items = await list_app_accounts(connection)
    return JSONResponse({"items": items}, status_code=200)


@app.post("/internal/operations/app-accounts/{principal_id}/fibon-grants", tags=["operations"])
async def grant_app_account_fibon(
    principal_id: UUID, payload: FibonGrantRequest, request: Request, operator: Operator
) -> JSONResponse:
    operator.require("operations.approve")
    from edgemint.billing.app_fibon import grant_app_fibon, is_app_account

    key = _grant_idempotency_key(request)
    amount_atomic = _grant_amount_atomic(payload.amountFibon)
    try:
        async with transaction(isolation="READ COMMITTED") as connection:
            if not await is_app_account(connection, principal_id):
                raise operations_error("TENANT_RESOURCE_NOT_FOUND", detail="app account not found")
            grant, created = await grant_app_fibon(
                connection,
                principal_id=principal_id,
                amount_atomic=amount_atomic,
                reason=payload.reason,
                granted_by=operator.operator_id,
                idempotency_key=key,
            )
    except ValueError as exc:
        raise _grant_value_error(exc) from exc
    if created:
        operations_service.record_admin_change(
            operator_id=operator.operator_id,
            action=f"fibon.grant.app:{amount_atomic}",
            email=str(principal_id),
        )
    return JSONResponse(
        {**grant, "principalId": str(principal_id), "created": created},
        status_code=201 if created else 200,
    )


def _settings_body() -> dict[str, Any]:
    from edgemint.billing.platform_settings import current_settings, public_view, settings_history

    return {"settings": public_view(current_settings()), "history": settings_history(20)}


@app.get("/internal/operations/settings", tags=["operations"])
async def get_platform_settings(operator: Operator) -> JSONResponse:
    operator.require("operations.read")
    import asyncio

    return JSONResponse(await asyncio.to_thread(_settings_body), status_code=200)


@app.put("/internal/operations/settings", tags=["operations"])
async def put_platform_settings(
    operator: Operator, payload: dict[str, Any] = Body(...)  # noqa: B008
) -> JSONResponse:
    operator.require("operations.approve")
    import asyncio

    from edgemint.billing.platform_settings import API_NAMES, PlatformSettingsError, apply_update

    by_api_name = {api: key for key, api in API_NAMES.items()}
    unknown = sorted(name for name in payload if name not in by_api_name)
    if unknown:
        raise operations_error("SETTING_INVALID", detail=f"unknown settings: {', '.join(unknown)}")
    patch = {by_api_name[name]: value for name, value in payload.items()}
    try:
        await asyncio.to_thread(
            apply_update, patch, actor=operator.operator_id, mfa_verified=operator.mfa_verified
        )
    except PlatformSettingsError as exc:
        if exc.code == "MFA_REQUIRED":
            raise operations_error("MFA_REQUIRED", detail=exc.detail) from exc
        if exc.code == "SETTINGS_ENCRYPTION_UNAVAILABLE":
            raise operations_error("SETTINGS_ENCRYPTION_UNAVAILABLE", detail=exc.detail) from exc
        raise operations_error("SETTING_INVALID", detail=exc.detail) from exc
    operations_service.record_admin_change(
        operator_id=operator.operator_id,
        action="settings.update:" + ",".join(sorted(patch)),
        email=operator.operator_id,
    )
    return JSONResponse(await asyncio.to_thread(_settings_body), status_code=200)


def _published_worker_app() -> dict[str, object] | None:
    try:
        release = resolve_worker_app_release(get_settings())
    except WorkerAppReleaseError:
        return None
    return {"versionName": release.version_name, "versionCode": release.version_code}


def _mark_updated_workers(
    items: list[dict[str, Any]],
    release: dict[str, object] | None,
) -> None:
    release_name = release.get("versionName") if release else None
    release_code = release.get("versionCode") if release else None
    for item in items:
        version = item.get("appVersion")
        code = item.get("appVersionCode")
        item["appUpdated"] = worker_has_current_app(
            app_version=version if isinstance(version, str) else None,
            app_version_code=code if type(code) is int else None,
            release_name=release_name if isinstance(release_name, str) else None,
            release_code=release_code if type(release_code) is int else None,
        )


@app.get("/internal/operations/worker-devices", tags=["operations"])
async def worker_devices(operator: Operator) -> JSONResponse:
    operator.require("operations.read")
    async with transaction(isolation="READ COMMITTED") as connection:
        items = await list_worker_device_overview(connection)
    release = _published_worker_app()
    _mark_updated_workers(items, release)
    return JSONResponse({"items": items, "release": release}, status_code=200)


_LOG_SUMMARY_WINDOWS = {
    "1h": timedelta(hours=1),
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
}


@app.get("/internal/operations/worker-logs", tags=["operations"])
async def worker_logs(
    operator: Operator,
    query: Annotated[WorkerAppEventQuery, Query()],
) -> JSONResponse:
    operator.require("operations.read")
    async with transaction(isolation="READ COMMITTED") as connection:
        body = await list_worker_app_events(connection, query)
    return JSONResponse(body, status_code=200)


@app.get("/internal/operations/worker-logs/summary", tags=["operations"])
async def worker_logs_summary(
    operator: Operator,
    window: str = "24h",
    phase: str | None = None,
) -> JSONResponse:
    operator.require("operations.read")
    span = _LOG_SUMMARY_WINDOWS.get(window)
    if span is None:
        raise operations_error(
            "INPUT_SCHEMA_INVALID", detail=f"window must be one of {sorted(_LOG_SUMMARY_WINDOWS)}"
        )
    async with transaction(isolation="READ COMMITTED") as connection:
        body = await summarize_worker_app_events(connection, window=span, phase=phase)
    return JSONResponse({"window": window, **body}, status_code=200)


@app.get("/internal/operations/consensus-logs", tags=["operations"])
async def consensus_logs(
    operator: Operator,
    query: Annotated[ConsensusLogQuery, Query()],
) -> JSONResponse:
    operator.require("operations.read")
    async with transaction(isolation="READ COMMITTED") as connection:
        body = await list_consensus_events(connection, query)
    return JSONResponse(body, status_code=200)


@app.get("/internal/operations/consensus-logs/summary", tags=["operations"])
async def consensus_logs_summary(
    operator: Operator,
    window: str = "24h",
    runId: str | None = None,
) -> JSONResponse:
    operator.require("operations.read")
    span = _LOG_SUMMARY_WINDOWS.get(window)
    if span is None:
        raise operations_error(
            "INPUT_SCHEMA_INVALID", detail=f"window must be one of {sorted(_LOG_SUMMARY_WINDOWS)}"
        )
    async with transaction(isolation="READ COMMITTED") as connection:
        body = await summarize_consensus_events(connection, window=span, run_id=runId)
    return JSONResponse({"window": window, **body}, status_code=200)


class ExperimentStartRequest(BaseModel):
    workspaceId: UUID | None = None
    maxOpenTasks: int = Field(default=6, ge=1, le=50)
    maxCases: int | None = Field(default=None, ge=1, le=100)


def _experiment_dev_only() -> None:
    if not dev_login_enabled(get_settings()):
        raise operations_error("TASK_MONITOR_UNAVAILABLE", detail="the experiment runs only in development")


@app.post("/internal/operations/consensus-experiment/start", tags=["operations"])
async def consensus_experiment_start(
    operator: Operator, payload: Annotated[ExperimentStartRequest, Body()]
) -> JSONResponse:
    operator.require("operations.approve")
    _experiment_dev_only()
    body = await call_experiment(
        "POST",
        "/start",
        json={
            "startedBy": operator.operator_id,
            "workspaceId": str(payload.workspaceId) if payload.workspaceId else None,
            "maxOpenTasks": payload.maxOpenTasks,
            "maxCases": payload.maxCases,
        },
    )
    run = body.get("run") or {}
    operations_service.record_admin_change(
        operator_id=operator.operator_id,
        action="consensus.experiment.start",
        email=str(run.get("runId") or "unknown"),
    )
    return JSONResponse(body, status_code=201)


@app.post("/internal/operations/consensus-experiment/stop", tags=["operations"])
async def consensus_experiment_stop(operator: Operator) -> JSONResponse:
    operator.require("operations.mutate.low")
    _experiment_dev_only()
    body = await call_experiment("POST", "/stop")
    run = body.get("run") or {}
    operations_service.record_admin_change(
        operator_id=operator.operator_id,
        action="consensus.experiment.stop",
        email=str(run.get("runId") or "unknown"),
    )
    return JSONResponse(body, status_code=200)


@app.get("/internal/operations/consensus-experiment/status", tags=["operations"])
async def consensus_experiment_status(operator: Operator, runId: str | None = None) -> JSONResponse:
    operator.require("operations.read")
    _experiment_dev_only()
    return JSONResponse(await call_experiment("GET", "/status", params={"runId": runId} if runId else None))


@app.get("/internal/operations/consensus-experiment/report", tags=["operations"])
async def consensus_experiment_report(operator: Operator, runId: str | None = None) -> JSONResponse:
    operator.require("operations.read")
    _experiment_dev_only()
    return JSONResponse(await call_experiment("GET", "/report", params={"runId": runId} if runId else None))


@app.get("/internal/operations/consensus-experiment/runs", tags=["operations"])
async def consensus_experiment_runs(operator: Operator) -> JSONResponse:
    operator.require("operations.read")
    _experiment_dev_only()
    return JSONResponse(await call_experiment("GET", "/runs"))


async def _task_monitor() -> dict[str, object]:
    if not dev_login_enabled(get_settings()):
        raise operations_error("TASK_MONITOR_UNAVAILABLE", detail="only dev task state is wired")
    try:
        tasks, state = await fetch_dev_sources()
    except TaskMonitorUnavailable as exc:
        raise operations_error("UPSTREAM_UNAVAILABLE", detail=exc.source) from exc
    async with transaction(isolation="READ COMMITTED") as connection:
        devices = await load_devices(connection, device_ids_in(state))
        monitor = build_task_monitor(tasks, state, devices)
        credits = await credits_by_task(connection, [str(item["id"]) for item in monitor["items"]])
    return with_tokens_given(monitor, credits)


@app.get("/internal/operations/task-monitor", tags=["operations"])
async def task_monitor(operator: Operator) -> JSONResponse:
    operator.require("operations.read")
    return JSONResponse(await _task_monitor(), status_code=200)


@app.post("/internal/operations/tasks/{task_id}:cancel", tags=["operations"])
async def cancel_task(task_id: str, operator: Operator) -> JSONResponse:
    operator.require("operations.mutate.low")
    if not dev_login_enabled(get_settings()):
        raise operations_error("TASK_MONITOR_UNAVAILABLE", detail="only dev task state is wired")
    try:
        body = await cancel_monitored_task(task_id)
    except TaskNotFound:
        raise operations_error("TENANT_RESOURCE_NOT_FOUND") from None
    except TaskMonitorUnavailable as exc:
        raise operations_error("UPSTREAM_UNAVAILABLE", detail=exc.source) from exc
    return JSONResponse(body, status_code=200)


@app.get("/internal/operations/overview", tags=["operations"])
async def overview(operator: Operator) -> JSONResponse:
    operator.require("operations.read")
    async with transaction(isolation="READ COMMITTED") as connection:
        workers = await list_worker_device_overview(connection)
        issued_atomic = await sum_credited_points(connection)
    tasks: dict[str, object] | None
    task_error: str | None = None
    sold_atomic: int | None = None
    try:
        summary = (await _task_monitor())["summary"]
        tasks = summary  # type: ignore[assignment]
        raw_sold = summary.get("soldAtomic") if isinstance(summary, dict) else None
        if type(raw_sold) is int and raw_sold >= 0:
            sold_atomic = raw_sold
    except OperationsServiceError as exc:
        tasks = None
        task_error = exc.detail or exc.code
    return JSONResponse(
        {
            "workers": {
                "total": len(workers),
                "byPresence": dict(Counter(w["presence"] for w in workers)),
                "byActivity": dict(Counter(w["activity"] for w in workers)),
                "lowBattery": sum(
                    1
                    for w in workers
                    if w["presence"] == "online"
                    and w["battery"]["levelBps"] is not None
                    and w["battery"]["levelBps"] < 2_000
                    and not w["battery"]["charging"]
                ),
                "hotDevices": sum(
                    1
                    for w in workers
                    if w["presence"] == "online" and w["thermalState"] in {"serious", "critical"}
                ),
            },
            "tasks": tasks,
            "tasksError": task_error,
            "tokens": {"soldAtomic": sold_atomic, "issuedAtomic": issued_atomic},
        },
        status_code=200,
    )


@app.post("/internal/operations/actions:submit", tags=["operations"])
async def submit_action(payload: OperatorActionRequest, operator: Operator) -> JSONResponse:
    body = operations_service.submit_mutating_action(
        operator_id=operator.operator_id,
        role=operator.role,
        action=payload.action,
        resource_id=payload.resourceId,
        reason_code=payload.reasonCode,
        ticket_id=payload.ticketId,
        expected_version=payload.expectedVersion,
        permission="operations.mutate.low",
    )
    status = 202 if body.get("status") == "pending_approval" else 200
    return JSONResponse(body, status_code=status)


@app.post("/internal/operations/approvals/{approval_id}:approve", tags=["operations"])
async def approve_action(approval_id: str, operator: Operator) -> JSONResponse:
    body = operations_service.approve_action(
        approver_id=operator.operator_id,
        role=operator.role,
        approval_id=approval_id,
    )
    return JSONResponse(body, status_code=200)


@app.post("/internal/operations/break-glass:activate", tags=["operations"])
async def activate_break_glass(payload: BreakGlassRequest, operator: Operator) -> JSONResponse:
    session = operations_service.activate_break_glass(
        operator_id=operator.operator_id,
        role=operator.role,
        reason_code=payload.reasonCode,
        ticket_id=payload.ticketId,
    )
    return JSONResponse(
        {
            "sessionId": session.session_id,
            "expiresAt": session.expires_at.isoformat(),
            "paged": session.paged,
            "reviewRequired": not session.reviewed,
        },
        status_code=201,
    )


@app.post("/internal/operations/exports:audited", tags=["operations"])
async def export_audited(payload: ExportRequest, operator: Operator) -> JSONResponse:
    operator.require("operations.read")
    return JSONResponse(
        operations_service.export_audited_view(view=payload.view, operator_id=operator.operator_id),
        status_code=200,
    )


@app.get("/internal/operations/audit-log", tags=["operations"])
async def audit_log(operator: Operator) -> JSONResponse:
    operator.require("operations.read")
    return JSONResponse(
        {
            "items": [
                {
                    "auditId": item.audit_id,
                    "operatorId": item.operator_id,
                    "action": item.action,
                    "resourceId": item.resource_id,
                    "reasonCode": item.reason_code,
                    "ticketId": item.ticket_id,
                    "expectedVersion": item.expected_version,
                    "occurredAt": item.occurred_at,
                    "breakGlass": item.break_glass,
                }
                for item in operations_service.audit_log
            ]
        },
        status_code=200,
    )


@app.get("/internal/operations/session-recording/hooks", tags=["operations"])
async def session_recording_hooks(operator: Operator) -> JSONResponse:
    operator.require("operations.read")
    return JSONResponse({"items": operations_service.session_recording_hooks}, status_code=200)
