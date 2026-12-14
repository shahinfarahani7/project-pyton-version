from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, StrictInt

from edgemint.building_blocks.database import transaction
from edgemint.building_blocks.settings import get_settings
from edgemint.dev import email_otp, fixtures, portal_files, task_events, task_type_catalog
from edgemint.security import api_key_store
from edgemint.security.account_audience import (
    ACCOUNT_AUDIENCE_MISMATCH,
    APP_AUDIENCE,
    effective_session_audience,
)
from edgemint.security.api_key_directory import ApiKeyError
from edgemint.security.api_key_directory import directory as api_key_directory
from edgemint.security.api_key_rate_limit import (
    DEFAULT_API_KEY_RATE_LIMIT,
    DEFAULT_API_KEY_RATE_WINDOW_SECONDS,
    rate_limit_headers,
)
from edgemint.security.api_key_rate_limit import limiter as api_key_rate_limiter
from edgemint.security.api_key_usage import usage as api_key_usage
from edgemint.security.problems import raise_auth_error
from edgemint.security.tokens import BrowserSessionRecord, BrowserSessionStore

try:
    from edgemint.tasks.catalog_closure import validate_queue_admission
    from edgemint.tasks.errors import TaskServiceError
except ModuleNotFoundError:
    validate_queue_admission = None  # type: ignore[misc, assignment]

    class TaskServiceError(Exception):  # noqa: N818
        status = 422
        code = "TASK_CREATE_FAILED"

try:
    from edgemint.results.text_summarize_constraints import (
        SummarizeConstraintsError,
        parse_summarize_constraints,
    )
except ModuleNotFoundError:

    class SummarizeConstraintsError(ValueError):
        pass

    def parse_summarize_constraints(raw: dict[str, Any]) -> Any:  # noqa: ARG001
        return None

router = APIRouter()
session_store = BrowserSessionStore()

_MAX_INPUT_TEXT_CHARS = 32_000
_MAX_INSTRUCTIONS_CHARS = 8_000


def _bounded_form_text(
    value: object | None,
    *,
    max_length: int,
    error_code: str,
) -> str | None:
    if value is None:
        return None
    text = str(value)
    if len(text) > max_length:
        raise ValueError(error_code)
    return text


class FibonPurchaseRequest(BaseModel):
    amountMicroUsd: StrictInt = Field(gt=0, le=10_000_000_000)


class DevCreateTaskRequest(BaseModel):
    """Public JSON body is a single prompt. The portal may still send a task type."""

    prompt: str | None = Field(default=None, max_length=32_000)
    taskType: str | None = Field(default=None, max_length=128)
    inputText: str | None = Field(default=None, max_length=32_000)
    instructions: str | None = Field(default=None, max_length=8_000)
    summarizeOptions: dict[str, Any] | None = None


class DevCreateApiKeyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    scopes: list[str] = Field(min_length=1, max_length=8)
    expiresAt: datetime | None = None
    allowedCidrs: list[str] = Field(default_factory=list, max_length=20)


class SupportMessageRequest(BaseModel):
    subject: str = Field(min_length=1, max_length=120)
    message: str = Field(min_length=1, max_length=4000)


_API_KEY_HEADER = "X-EdgeMint-Key"


def _idempotency_key(request: Request) -> str:
    raw = request.headers.get("Idempotency-Key")
    if raw is None or not raw.strip():
        raise HTTPException(400, "IDEMPOTENCY_KEY_REQUIRED")
    key = raw.strip()
    if len(key) < 16 or len(key) > 128:
        raise HTTPException(400, "IDEMPOTENCY_KEY_INVALID")
    return key


def _client_ip(request: Request) -> str | None:
    if request.client is None:
        return None
    return request.client.host


def _api_key_rate_policy() -> tuple[int, int]:
    settings = get_settings()
    limit = getattr(settings, "api_key_rate_limit", DEFAULT_API_KEY_RATE_LIMIT)
    window_seconds = getattr(settings, "api_key_rate_window_seconds", DEFAULT_API_KEY_RATE_WINDOW_SECONDS)
    try:
        limit_value = int(limit)
        window_value = int(window_seconds)
    except (TypeError, ValueError):
        return DEFAULT_API_KEY_RATE_LIMIT, DEFAULT_API_KEY_RATE_WINDOW_SECONDS
    if limit_value < 1 or window_value < 1:
        return DEFAULT_API_KEY_RATE_LIMIT, DEFAULT_API_KEY_RATE_WINDOW_SECONDS
    return limit_value, window_value


def _apply_rate_limit_headers(response: Response, headers: dict[str, str]) -> None:
    for name, value in headers.items():
        response.headers[name] = value


def _api_key_task_wait_seconds() -> float:
    """How long an API-key submission stays open for the phone result. 0 returns immediately."""
    raw = getattr(get_settings(), "api_key_task_wait_seconds", 0)
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        return 0.0
    if seconds < 0:
        return 0.0
    return seconds


async def _await_api_key_task_result(
    workspace_id: UUID,
    task_id: str,
    queue: asyncio.Queue[str],
    wait_seconds: float,
) -> dict:
    """Block the API-key request until the task is finished, then return that task."""
    deadline = time.monotonic() + wait_seconds
    while True:
        task = fixtures.dev_task(workspace_id, task_id)
        if task is not None and task.get("lifecycleStatus") in fixtures._TERMINAL_PORTAL_LIFECYCLE:
            return task_type_catalog.enrich_task_row(task)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise HTTPException(
                504,
                "TASK_RESULT_TIMEOUT",
                headers={"X-EdgeMint-Task-Id": task_id},
            )
        try:
            await asyncio.wait_for(queue.get(), timeout=min(0.5, remaining))
        except TimeoutError:
            continue


async def _hydrate_api_keys(workspace_id: UUID) -> None:
    if not get_settings().database_url or api_key_directory.is_hydrated(workspace_id):
        return
    async with transaction(workspace_id=workspace_id) as connection:
        await api_key_store.hydrate(connection, api_key_directory, workspace_id)


async def _authorize_task_workspace(
    request: Request,
    response: Response,
    workspace_id: UUID,
    *,
    write: bool,
    record_success: bool = True,
) -> str | None:
    """Accept a browser session or a workspace task API key; return the key id when a key was used."""
    raw_key = request.headers.get(_API_KEY_HEADER)
    if raw_key is not None:
        await _hydrate_api_keys(workspace_id)
        client_ip = _client_ip(request)
        decision = api_key_directory.authenticate(raw_key, client_ip=client_ip)
        if decision is None:
            raise_auth_error("AUTH_INVALID_CREDENTIAL")
            return None

        limit, window_seconds = _api_key_rate_policy()
        verdict = api_key_rate_limiter.consume(
            decision.key_id,
            limit=limit,
            window_seconds=window_seconds,
        )
        limit_headers = rate_limit_headers(verdict)
        _apply_rate_limit_headers(response, limit_headers)
        if not verdict.allowed:
            api_key_usage.record(
                decision.key_id, decision.workspace_id, kind="request", ok=False, client_ip=client_ip
            )
            raise HTTPException(429, "API_KEY_RATE_LIMITED", headers=limit_headers)

        def deny(status: int, code: str) -> None:
            api_key_usage.record(
                decision.key_id, decision.workspace_id, kind="request", ok=False, client_ip=client_ip
            )
            raise HTTPException(status, code, headers=limit_headers)

        if decision.denied_code is not None:
            deny(403, decision.denied_code)
        if decision.workspace_id != workspace_id:
            deny(403, "WORKSPACE_SESSION_MISMATCH")
        scope = "customer.tasks:write" if write else "customer.tasks:read"
        if scope not in decision.scopes:
            api_key_usage.record(
                decision.key_id, decision.workspace_id, kind="request", ok=False, client_ip=client_ip
            )
            raise_auth_error("AUTH_SCOPE_REQUIRED", status=403, headers=limit_headers)
        if record_success:
            api_key_usage.record(decision.key_id, workspace_id, kind="request", ok=True, client_ip=client_ip)
        return decision.key_id
    session = await require_dev_portal_session(request, response)
    _ensure_workspace_access(session, workspace_id)
    return None


async def _read_uploaded_file(upload: object | None) -> tuple[str | None, str | None, bytes | None]:
    """Accept Starlette or FastAPI UploadFile (isinstance checks differ across versions)."""
    if upload is None or not hasattr(upload, "read"):
        return None, None, None
    file_name = getattr(upload, "filename", None) or getattr(upload, "name", None)
    if not file_name:
        return None, None, None
    file_bytes = await upload.read()  # type: ignore[union-attr]
    file_mime = getattr(upload, "content_type", None)
    return str(file_name), file_mime, file_bytes


def _parse_summarize_options(raw: object | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise HTTPException(422, "SUMMARIZE_OPTIONS_INVALID_JSON") from exc
        if not isinstance(parsed, dict):
            raise HTTPException(422, "SUMMARIZE_OPTIONS_MUST_BE_OBJECT")
        raw = parsed
    if not isinstance(raw, dict):
        raise HTTPException(422, "SUMMARIZE_OPTIONS_MUST_BE_OBJECT")
    try:
        constraints = parse_summarize_constraints(raw)
    except SummarizeConstraintsError as exc:
        raise HTTPException(422, str(exc)) from exc
    if constraints is None:
        return None
    return raw


async def _create_task_from_form(
    workspace_id: UUID,
    *,
    task_type: str,
    input_text: str | None,
    instructions: str | None,
    file_name: str | None,
    file_mime: str | None,
    file_bytes: bytes | None,
    summarize_options: dict[str, Any] | None = None,
) -> dict:
    settings = get_settings()
    if settings.environment in {"development", "test"}:
        task_type_catalog.reload_catalog_cache()
    normalized_type = task_type.strip()
    if not normalized_type:
        raise HTTPException(422, "TASK_TYPE_REQUIRED")
    if task_type_catalog.get_task_type(normalized_type) is None:
        raise HTTPException(422, "UNSUPPORTED_TASK_TYPE")
    try:
        try:
            if validate_queue_admission is not None:
                validate_queue_admission(catalog_code=normalized_type, mode="baseline")
        except ModuleNotFoundError:
            pass
        task_type_catalog.validate_task_submission(
            task_type=task_type,
            input_text=input_text,
            instructions=instructions,
            file_name=file_name,
            file_mime=file_mime,
            file_bytes=file_bytes,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except TaskServiceError as exc:
        raise HTTPException(exc.status, exc.code) from exc
    task = fixtures.create_dev_task(
        workspace_id,
        task_type=task_type.strip(),
        input_text=input_text,
        instructions=instructions,
        file_name=file_name,
        file_mime=file_mime,
        file_bytes=file_bytes,
        summarize_options=summarize_options,
    )
    return task_type_catalog.enrich_task_row(task)


async def require_dev_portal_session(request: Request, response: Response) -> BrowserSessionRecord:
    settings = get_settings()
    if settings.environment not in {"development", "test"}:
        raise HTTPException(503, "DEV_PORTAL_API_DISABLED")

    await email_otp.hydrate_local_accounts()

    session_token = BrowserSessionStore.read_session_cookie(
        request.cookies, environment=get_settings().environment
    )
    if not session_token:
        raise_auth_error("AUTH_INVALID_CREDENTIAL")

    from edgemint.services.api_gateway import browser_session_ttl

    absolute_ttl, idle_ttl = browser_session_ttl(
        None,
        settings_ttl_seconds=settings.worker_session_ttl_seconds,
    )
    # Task polling updates this same session row from several requests at once.
    # READ COMMITTED lets those slides commit instead of aborting the portal request.
    async with transaction(isolation="READ COMMITTED") as connection:
        record = await session_store.load_by_token(connection, session_token=session_token)
        if record is None or not record.is_active():
            raise_auth_error("AUTH_SESSION_REVOKED")
        audience = effective_session_audience(
            record.audience, email_otp.audience_for_principal(record.principal_id)
        )
        if audience == APP_AUDIENCE:
            raise_auth_error(
                ACCOUNT_AUDIENCE_MISMATCH,
                status=403,
                detail="app accounts cannot use the customer portal",
            )
        await session_store.slide_expiry(
            connection,
            session_id=record.session_id,
            absolute_ttl=absolute_ttl,
            idle_ttl=idle_ttl,
        )
    response.set_cookie(
        key=BrowserSessionStore.cookie_name(environment=settings.environment),
        value=session_token,
        httponly=True,
        secure=BrowserSessionStore.cookie_secure(environment=settings.environment),
        samesite="strict",
        path="/",
        max_age=int(absolute_ttl.total_seconds()),
    )
    return record


def _known_portal_principal(principal_id: UUID) -> bool:
    return fixtures.is_dev_principal(principal_id) or email_otp.is_registered_principal(principal_id)


def _ensure_workspace_access(session: BrowserSessionRecord, workspace_id: UUID) -> None:
    if not _known_portal_principal(session.principal_id):
        raise HTTPException(403, "WORKSPACE_ACCESS_DENIED")
    if session.workspace_id != workspace_id:
        raise HTTPException(403, "WORKSPACE_SESSION_MISMATCH")
    if not email_otp.principal_can_access_workspace(session.principal_id, workspace_id):
        if workspace_id in fixtures.DEV_WORKSPACE_IDS:
            raise HTTPException(403, "WORKSPACE_ACCESS_DENIED")
        raise HTTPException(404, "WORKSPACE_NOT_FOUND")


@router.get("/v1/me")
async def current_principal(session: BrowserSessionRecord = Depends(require_dev_portal_session)) -> dict:
    profile = email_otp.profile_for_principal(session.principal_id)
    if profile is not None:
        return profile
    if not fixtures.is_dev_principal(session.principal_id):
        return {
            "id": str(session.principal_id),
            "displayName": "Portal User",
            "email": None,
            "subject": str(session.principal_id),
        }
    return fixtures.dev_principal()


@router.get("/v1/workspaces")
async def list_workspaces(session: BrowserSessionRecord = Depends(require_dev_portal_session)) -> dict:
    if not _known_portal_principal(session.principal_id):
        return {"items": [], "page": fixtures.PAGE}
    return {"items": email_otp.workspaces_for_principal(session.principal_id), "page": fixtures.PAGE}


@router.get("/v1/task-types")
async def list_task_types(
    q: str | None = None,
    locale: str = "en",
    session: BrowserSessionRecord = Depends(require_dev_portal_session),
) -> dict:
    _ = session
    normalized_locale = "fa" if locale == "fa" else "en"
    return task_type_catalog.list_catalog(query=q, locale=normalized_locale)


@router.get("/v1/workspaces/{workspace_id}/tasks")
async def list_tasks(workspace_id: UUID, request: Request, response: Response) -> dict:
    await _authorize_task_workspace(request, response, workspace_id, write=False)
    await asyncio.to_thread(fixtures.sync_portal_tasks_running_from_workers)
    return task_type_catalog.enrich_task_list(fixtures.dev_tasks(workspace_id))


@router.get("/v1/workspaces/{workspace_id}/tasks/events")
async def stream_task_events(
    workspace_id: UUID,
    session: BrowserSessionRecord = Depends(require_dev_portal_session),
) -> StreamingResponse:
    """Push task create/update events to the portal (SSE — no polling)."""
    _ensure_workspace_access(session, workspace_id)

    async def event_stream():
        queue = await task_events.subscribe(workspace_id)
        try:
            yield "event: ready\ndata: {}\n\n"
            while True:
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=30.0)
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"
                    continue
                yield f"event: task\ndata: {payload}\n\n"
        finally:
            await task_events.unsubscribe(workspace_id, queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/v1/workspaces/{workspace_id}/tasks", status_code=201)
async def create_task(request: Request, response: Response, workspace_id: UUID) -> dict:
    key_id = await _authorize_task_workspace(
        request, response, workspace_id, write=True, record_success=False
    )
    if key_id is None:
        return await _create_task_body(request, workspace_id)
    wait_seconds = _api_key_task_wait_seconds()
    # Subscribe before create so a fast phone result is not missed.
    queue = await task_events.subscribe(workspace_id) if wait_seconds > 0 else None
    try:
        try:
            created = await _create_task_body(request, workspace_id)
        except Exception:
            api_key_usage.record(key_id, workspace_id, kind="task", ok=False, client_ip=_client_ip(request))
            raise
        api_key_usage.record(key_id, workspace_id, kind="task", ok=True, client_ip=_client_ip(request))
        if queue is None:
            return created
        return await _await_api_key_task_result(workspace_id, str(created["id"]), queue, wait_seconds)
    finally:
        if queue is not None:
            await task_events.unsubscribe(workspace_id, queue)


async def _create_task_body(request: Request, workspace_id: UUID) -> dict:
    content_type = request.headers.get("content-type", "")
    try:
        if "multipart/form-data" in content_type:
            form = await request.form()
            task_type = str(form.get("taskType") or "").strip()
            input_text = _bounded_form_text(
                form.get("inputText"),
                max_length=_MAX_INPUT_TEXT_CHARS,
                error_code="INPUT_TEXT_TOO_LONG",
            )
            instructions = _bounded_form_text(
                form.get("instructions"),
                max_length=_MAX_INSTRUCTIONS_CHARS,
                error_code="INSTRUCTIONS_TOO_LONG",
            )
            upload = form.get("inputFile")
            file_name, file_mime, file_bytes = await _read_uploaded_file(upload)
            return await _create_task_from_form(
                workspace_id,
                task_type=task_type,
                input_text=input_text,
                instructions=instructions,
                file_name=file_name,
                file_mime=file_mime,
                file_bytes=file_bytes,
                summarize_options=_parse_summarize_options(form.get("summarizeOptions")),
            )
        payload = DevCreateTaskRequest.model_validate(await request.json())
        prompt = payload.prompt.strip() if payload.prompt else ""
        if payload.prompt is not None and not prompt:
            raise ValueError("PROMPT_REQUIRED")
        if prompt:
            return await _create_task_from_form(
                workspace_id,
                task_type="text.direct",
                input_text=prompt,
                instructions=None,
                file_name=None,
                file_mime=None,
                file_bytes=None,
                summarize_options=None,
            )
        return await _create_task_from_form(
            workspace_id,
            task_type=payload.taskType or "",
            input_text=payload.inputText,
            instructions=payload.instructions,
            file_name=None,
            file_mime=None,
            file_bytes=None,
            summarize_options=payload.summarizeOptions,
        )
    except ValueError as exc:
        if str(exc) == "INPUT_FILE_TOO_LARGE":
            raise HTTPException(413, "INPUT_FILE_TOO_LARGE") from exc
        if str(exc) == "STORAGE_LIMIT_EXCEEDED":
            raise HTTPException(413, "STORAGE_LIMIT_EXCEEDED") from exc
        if str(exc) == "INSUFFICIENT_FIBONAI":
            raise HTTPException(409, "INSUFFICIENT_FIBONAI") from exc
        if str(exc) in {
            "UNSUPPORTED_TASK_TYPE",
            "INPUT_TEXT_REQUIRED",
            "INPUT_TEXT_TOO_LONG",
            "INSTRUCTIONS_TOO_LONG",
            "INPUT_IMAGE_REQUIRED",
            "INPUT_FILE_OR_TEXT_REQUIRED",
            "TASK_TYPE_REQUIRED",
            "PROMPT_REQUIRED",
            "FLEX_INPUT_MUST_BE_JSON_OBJECT",
        }:
            raise HTTPException(422, str(exc)) from exc
        raise HTTPException(500, "TASK_CREATE_FAILED") from exc


@router.get("/v1/workspaces/{workspace_id}/tasks/{task_id}")
async def get_task(workspace_id: UUID, task_id: str, request: Request, response: Response) -> dict:
    await _authorize_task_workspace(request, response, workspace_id, write=False)
    await asyncio.to_thread(fixtures.sync_portal_tasks_running_from_workers)
    task = fixtures.dev_task(workspace_id, task_id)
    if task is None:
        raise HTTPException(404, "TASK_NOT_FOUND")
    return task_type_catalog.enrich_task_row(task)


@router.post("/v1/workspaces/{workspace_id}/tasks/{task_id}:cancel")
async def cancel_task(
    workspace_id: UUID, task_id: str, request: Request, response: Response
) -> dict:
    await _authorize_task_workspace(request, response, workspace_id, write=True)
    task = fixtures.cancel_dev_task(workspace_id, task_id)
    if task is None:
        raise HTTPException(404, "TASK_NOT_FOUND")
    return task_type_catalog.enrich_task_row(task)


@router.get("/v1/workspaces/{workspace_id}/tasks/{task_id}/result-file")
async def get_task_result_file(
    workspace_id: UUID,
    task_id: str,
    request: Request,
    response: Response,
):
    from edgemint.dev import worker_task_inputs

    await _authorize_task_workspace(request, response, workspace_id, write=False)
    task = fixtures.dev_task(workspace_id, task_id)
    if task is None:
        raise HTTPException(404, "TASK_NOT_FOUND")
    blob = worker_task_inputs.result_content(task_id)
    if blob is None:
        raise HTTPException(404, "TASK_RESULT_NOT_FOUND")
    return worker_task_inputs.content_response(blob)


@router.get("/v1/webhook-endpoints")
async def list_webhooks(session: BrowserSessionRecord = Depends(require_dev_portal_session)) -> dict:
    return fixtures.dev_webhooks(session.workspace_id)


@router.get("/v1/api-keys/usage")
async def api_key_usage_summary(
    range: str = "week",  # noqa: A002
    session: BrowserSessionRecord = Depends(require_dev_portal_session),
) -> dict:
    try:
        return api_key_usage.summary(session.workspace_id, range)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/v1/api-keys")
async def list_api_keys(session: BrowserSessionRecord = Depends(require_dev_portal_session)) -> dict:
    await _hydrate_api_keys(session.workspace_id)
    listed = api_key_directory.list_public(session.workspace_id)
    limit, window_seconds = _api_key_rate_policy()
    listed["rateLimit"] = {"limit": limit, "windowSeconds": window_seconds}
    return listed


@router.post("/v1/api-keys", status_code=201)
async def create_api_key(
    request: Request,
    body: DevCreateApiKeyRequest,
    session: BrowserSessionRecord = Depends(require_dev_portal_session),
) -> dict:
    idempotency_key = _idempotency_key(request)
    try:
        if get_settings().database_url:
            async with transaction(workspace_id=session.workspace_id) as connection:
                return await api_key_store.create_api_key(
                    connection,
                    api_key_directory,
                    workspace_id=session.workspace_id,
                    principal_id=session.principal_id,
                    name=body.name,
                    scopes=body.scopes,
                    expires_at=body.expiresAt,
                    allowed_cidrs=body.allowedCidrs,
                    idempotency_key=idempotency_key,
                )
        return api_key_directory.create(
            workspace_id=session.workspace_id,
            principal_id=session.principal_id,
            name=body.name,
            scopes=body.scopes,
            expires_at=body.expiresAt,
            allowed_cidrs=body.allowedCidrs,
            idempotency_key=idempotency_key,
        )
    except ApiKeyError as exc:
        raise HTTPException(exc.status, exc.code) from exc


@router.post("/v1/api-keys/{key_id}:rotate")
async def rotate_api_key(
    key_id: str,
    request: Request,
    session: BrowserSessionRecord = Depends(require_dev_portal_session),
) -> dict:
    idempotency_key = _idempotency_key(request)
    try:
        if get_settings().database_url:
            async with transaction(workspace_id=session.workspace_id) as connection:
                return await api_key_store.rotate_api_key(
                    connection,
                    api_key_directory,
                    workspace_id=session.workspace_id,
                    principal_id=session.principal_id,
                    key_id=key_id,
                    idempotency_key=idempotency_key,
                )
        return api_key_directory.rotate(
            workspace_id=session.workspace_id,
            principal_id=session.principal_id,
            key_id=key_id,
            idempotency_key=idempotency_key,
        )
    except ApiKeyError as exc:
        raise HTTPException(exc.status, exc.code) from exc


@router.post("/v1/api-keys/{key_id}:revoke")
async def revoke_api_key(
    key_id: str,
    request: Request,
    session: BrowserSessionRecord = Depends(require_dev_portal_session),
) -> dict:
    idempotency_key = _idempotency_key(request)
    try:
        if get_settings().database_url:
            async with transaction(workspace_id=session.workspace_id) as connection:
                return await api_key_store.revoke_api_key(
                    connection,
                    api_key_directory,
                    workspace_id=session.workspace_id,
                    principal_id=session.principal_id,
                    key_id=key_id,
                    idempotency_key=idempotency_key,
                )
        return api_key_directory.revoke(
            workspace_id=session.workspace_id,
            principal_id=session.principal_id,
            key_id=key_id,
            idempotency_key=idempotency_key,
        )
    except ApiKeyError as exc:
        raise HTTPException(exc.status, exc.code) from exc


@router.get("/v1/workspaces/{workspace_id}/files")
async def list_workspace_files(workspace_id: UUID, request: Request, response: Response) -> dict:
    await _authorize_task_workspace(request, response, workspace_id, write=False)
    return portal_files.list_files(workspace_id)


@router.delete("/v1/workspaces/{workspace_id}/files/{file_id}")
async def delete_workspace_file(
    workspace_id: UUID,
    file_id: str,
    request: Request,
    response: Response,
) -> dict:
    await _authorize_task_workspace(request, response, workspace_id, write=True)
    deleted = portal_files.delete_file(workspace_id, file_id)
    if deleted is None:
        raise HTTPException(404, "FILE_NOT_FOUND")
    return {"id": file_id, "status": "deleted"}


@router.get("/v1/workspaces/{workspace_id}/usage")
async def workspace_usage(
    workspace_id: UUID,
    session: BrowserSessionRecord = Depends(require_dev_portal_session),
) -> dict:
    _ensure_workspace_access(session, workspace_id)
    return fixtures.dev_usage(workspace_id)


@router.get("/v1/workspaces/{workspace_id}/credit-balance")
async def workspace_balance(
    workspace_id: UUID,
    session: BrowserSessionRecord = Depends(require_dev_portal_session),
) -> dict:
    _ensure_workspace_access(session, workspace_id)
    return fixtures.dev_credit_balance(workspace_id)


@router.get("/v1/workspaces/{workspace_id}/wallets")
async def list_wallets(
    workspace_id: UUID,
    session: BrowserSessionRecord = Depends(require_dev_portal_session),
) -> dict:
    _ensure_workspace_access(session, workspace_id)
    return fixtures.dev_wallets(workspace_id)


@router.get("/v1/workspaces/{workspace_id}/fibon-purchases/config")
async def fibon_purchase_config(
    workspace_id: UUID,
    session: BrowserSessionRecord = Depends(require_dev_portal_session),
) -> dict[str, Any]:
    from edgemint.billing.stripe_checkout import payments_config

    _ensure_workspace_access(session, workspace_id)
    return payments_config()


@router.post("/v1/workspaces/{workspace_id}/fibon-purchases", status_code=201)
async def create_fibon_purchase(
    workspace_id: UUID,
    body: FibonPurchaseRequest,
    request: Request,
    session: BrowserSessionRecord = Depends(require_dev_portal_session),
) -> dict[str, Any]:
    from edgemint.billing.stripe_checkout import PaymentError, create_purchase

    _ensure_workspace_access(session, workspace_id)
    idempotency_key = _idempotency_key(request)
    try:
        purchase = await asyncio.to_thread(
            create_purchase,
            workspace_id=workspace_id,
            principal_id=session.principal_id,
            amount_micro_usd=body.amountMicroUsd,
            idempotency_key=idempotency_key,
        )
    except PaymentError as exc:
        raise HTTPException(exc.status, exc.code) from exc
    return purchase.public()


@router.get("/v1/workspaces/{workspace_id}/invoices")
async def workspace_invoices(
    workspace_id: UUID,
    session: BrowserSessionRecord = Depends(require_dev_portal_session),
) -> dict:
    _ensure_workspace_access(session, workspace_id)
    return fixtures.dev_invoices(workspace_id)


@router.get("/v1/workspaces/{workspace_id}/disputes")
async def workspace_disputes(
    workspace_id: UUID,
    session: BrowserSessionRecord = Depends(require_dev_portal_session),
) -> dict:
    _ensure_workspace_access(session, workspace_id)
    return fixtures.dev_disputes(workspace_id)


def _support_profile(session: BrowserSessionRecord) -> dict[str, Any]:
    profile = email_otp.profile_for_principal(session.principal_id)
    if profile is not None:
        return profile
    if fixtures.is_dev_principal(session.principal_id):
        return fixtures.dev_principal()
    return {
        "displayName": "Portal User",
        "email": None,
    }


@router.post("/v1/support-messages", status_code=202)
async def submit_support_message(
    body: SupportMessageRequest,
    session: BrowserSessionRecord = Depends(require_dev_portal_session),
) -> dict[str, bool]:
    from edgemint.dev.support_mail import (
        CustomerSupportMessage,
        SupportDeliveryError,
        deliver_customer_support,
        normalize_support_text,
    )

    try:
        subject, message = normalize_support_text(body.subject, body.message)
    except SupportDeliveryError as exc:
        raise HTTPException(exc.status, exc.code) from exc
    profile = _support_profile(session)
    raw_email = profile.get("email")
    request = CustomerSupportMessage(
        subject=subject,
        body=message,
        customer_name=str(profile.get("displayName") or "Portal User"),
        customer_email=raw_email if isinstance(raw_email, str) else None,
        principal_id=str(session.principal_id),
        workspace_id=str(session.workspace_id),
    )
    settings = get_settings()
    try:
        await asyncio.to_thread(
            deliver_customer_support,
            request,
            environment=settings.environment,
            principal_id=session.principal_id,
        )
    except SupportDeliveryError as exc:
        raise HTTPException(exc.status, exc.code) from exc
    return {"accepted": True}
