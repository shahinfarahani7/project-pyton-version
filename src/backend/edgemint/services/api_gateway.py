from __future__ import annotations

import logging
import os
import secrets
from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from uuid import UUID

from fastapi import Header, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.exception_handlers import http_exception_handler
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from edgemint.building_blocks.app import create_service_app
from edgemint.building_blocks.database import transaction
from edgemint.building_blocks.ids import public_id
from edgemint.building_blocks.settings import get_settings
from edgemint.security.account_audience import (
    ACCOUNT_AUDIENCE_MISMATCH,
    PORTAL_AUDIENCE,
    audience_from_client_header,
    effective_session_audience,
)
from edgemint.security.context import AuthorizationContext, PrincipalContext, PrincipalKind
from edgemint.security.problems import raise_auth_error, request_trace_id
from edgemint.security.tokens import BrowserSessionStore, DelegatedTokenService, write_audit_event

if TYPE_CHECKING:
    from edgemint.dev.email_otp import IssuedChallenge

_log = logging.getLogger(__name__)
_CONSENSUS_SWEEP_SECONDS = 15


async def _consensus_sweep_forever() -> None:
    """Resume consensus sessions after restarts and deadlines. Returns at once when consensus is off."""
    import asyncio

    from edgemint.consensus.config import current_config

    if get_settings().environment not in {"development", "test"}:
        return
    try:
        from edgemint.dev.consensus_experiment import experiment
        from edgemint.dev.durable_inputs import purge_expired_inputs

        await run_in_threadpool(purge_expired_inputs)
        # An experiment that was running when the process stopped continues where it was.
        await run_in_threadpool(experiment().resume_active_run)
    except Exception:
        _log.exception("consensus experiment resume failed")
    if not current_config().enabled:
        return
    from edgemint.dev import consensus_bridge

    while True:
        try:
            await run_in_threadpool(consensus_bridge.sweep)
        except Exception:
            _log.exception("consensus sweep failed")
        await asyncio.sleep(_CONSENSUS_SWEEP_SECONDS)


app = create_service_app("api-gateway", background=_consensus_sweep_forever)


@app.exception_handler(StarletteHTTPException)
async def _http_exception_with_dev_log(request: Request, exc: StarletteHTTPException) -> Response:
    path = request.url.path
    if exc.status_code >= 400 and path.startswith(("/v1/dev/worker/", "/internal/dev/")):
        from edgemint.dev.dev_worker_api import log_rejected_request

        log_rejected_request(path, dict(request.path_params), exc.status_code, exc.detail)
    return await http_exception_handler(request, exc)


settings = get_settings()
session_store = BrowserSessionStore()
token_service = DelegatedTokenService(settings)

if settings.environment in {"development", "test"}:
    from edgemint.dev.consensus_experiment_api import router as dev_experiment_router
    from edgemint.dev.dev_worker_api import router as dev_worker_router
    from edgemint.dev.portal_api import router as dev_portal_router

    app.include_router(dev_portal_router, tags=["customer-portal-dev"])
    app.include_router(dev_worker_router, tags=["worker-dev"])
    app.include_router(dev_experiment_router, tags=["consensus-experiment-dev"])


class SessionCreateRequest(BaseModel):
    principalId: UUID
    workspaceId: UUID
    permissions: list[str] = Field(min_length=1)


WORKER_CLIENT_HEADER = "X-Edgemint-Client"
_PORTAL_SESSION_TTL = timedelta(days=30)


def browser_session_ttl(
    client_header: str | None,
    *,
    settings_ttl_seconds: int,
) -> tuple[timedelta, timedelta]:
    """Worker and customer-portal sign-in last one month and slide on each visit."""
    if (client_header or "").strip().lower() == "worker":
        worker_ttl = timedelta(seconds=settings_ttl_seconds)
        return worker_ttl, worker_ttl
    return _PORTAL_SESSION_TTL, _PORTAL_SESSION_TTL


class SessionResponse(BaseModel):
    sessionPublicId: str
    workspaceId: UUID
    authorizationGeneration: int
    expiresAt: datetime
    role: str = "customer"
    operationsAdmin: bool = False


class OperationsHandoffResponse(BaseModel):
    handoffCode: str
    expiresInSeconds: int
    role: str


class DelegatedTokenResponse(BaseModel):
    accessToken: str
    tokenType: str = "Bearer"
    expiresInSeconds: int


class EmailOtpChallengeRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)


class EmailOtpChallengeResponse(BaseModel):
    challengeId: str
    expiresInSeconds: int
    emailDispatched: bool = False
    devCode: str | None = None


class EmailOtpVerifyRequest(BaseModel):
    challengeId: str = Field(min_length=4, max_length=80)
    email: str = Field(min_length=3, max_length=254)
    code: str = Field(min_length=6, max_length=6)


class EmailPasswordRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class SignupGrantResponse(BaseModel):
    signupToken: str
    expiresInSeconds: int


class EmailSignupCompleteRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    signupToken: str = Field(min_length=16, max_length=200)
    password: str = Field(min_length=1, max_length=128)


class PasswordResetGrantResponse(BaseModel):
    resetToken: str
    expiresInSeconds: int


class PasswordResetCompleteRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    resetToken: str = Field(min_length=16, max_length=200)
    password: str = Field(min_length=1, max_length=128)


def _require_local_bff() -> None:
    if settings.environment not in {"development", "test"}:
        raise HTTPException(503, "OIDC_BFF_NOT_CONFIGURED")


def _try_send_otp(recipient: str, code: str, purpose: str = "login") -> bool:
    from edgemint.dev.email_otp import deliver_otp_email, smtp_config_from_env

    try:
        config = smtp_config_from_env(os.environ, environment=settings.environment)
    except ValueError as exc:
        _log.error("OTP email not sent: %s", exc)
        return False
    if config is None:
        return False
    try:
        deliver_otp_email(recipient, code, config=config, purpose=purpose)
    except OSError as exc:
        _log.warning("OTP email delivery via %s:%s failed: %s", config.host, config.port, exc)
        return False
    return True


async def _operations_admin_role(email: str | None) -> str | None:
    if not email:
        return None
    from edgemint.operations.portal_admin import admin_roles, normalize_admin_email, resolve_admin_role

    try:
        normalized = normalize_admin_email(email)
    except ValueError:
        return None
    try:
        async with transaction(isolation="READ COMMITTED") as connection:
            return await resolve_admin_role(connection, settings, normalized)
    except Exception:
        return admin_roles(settings).get(normalized)


def _request_audience(request: Request) -> str:
    return audience_from_client_header(request.headers.get(WORKER_CLIENT_HEADER))


async def _issue_browser_session(
    response: Response,
    request: Request,
    *,
    principal_id: UUID,
    workspace_id: UUID,
    details: dict[str, object],
    role: str = "customer",
    email: str | None = None,
    audience: str | None = None,
) -> SessionResponse:
    absolute_ttl, idle_ttl = browser_session_ttl(
        request.headers.get(WORKER_CLIENT_HEADER),
        settings_ttl_seconds=settings.worker_session_ttl_seconds,
    )
    session_token = secrets.token_urlsafe(32)
    csrf_secret = secrets.token_urlsafe(32)
    session_public_id = public_id("ses")
    session_audience = audience or _request_audience(request)
    admin_role = await _operations_admin_role(email) if session_audience == PORTAL_AUDIENCE else None
    async with transaction(workspace_id=workspace_id) as connection:
        record = await session_store.create_session(
            connection,
            public_id=session_public_id,
            principal_id=principal_id,
            workspace_id=workspace_id,
            session_token=session_token,
            csrf_secret=csrf_secret,
            absolute_ttl=absolute_ttl,
            idle_ttl=idle_ttl,
            audience=session_audience,
        )
        await write_audit_event(
            connection,
            workspace_id=workspace_id,
            actor_id=str(principal_id),
            action="auth.session.created",
            resource_type="browser_session",
            resource_id=session_public_id,
            details={
                **details,
                "audience": session_audience,
                "authorizationGeneration": record.authorization_generation,
            },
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
    response.headers[BrowserSessionStore.CSRF_HEADER] = csrf_secret
    return SessionResponse(
        sessionPublicId=session_public_id,
        workspaceId=workspace_id,
        authorizationGeneration=record.authorization_generation,
        expiresAt=record.absolute_expires_at,
        role=role,
        operationsAdmin=admin_role is not None,
    )


@app.post("/auth/sessions", response_model=SessionResponse, tags=["auth"])
async def create_browser_session(
    payload: SessionCreateRequest,
    request: Request,
    response: Response,
) -> SessionResponse:
    _require_local_bff()
    return await _issue_browser_session(
        response,
        request,
        principal_id=payload.principalId,
        workspace_id=payload.workspaceId,
        details={},
    )


@app.post(
    "/auth/email-otp/challenges",
    response_model=EmailOtpChallengeResponse,
    response_model_exclude_none=True,
    tags=["auth"],
)
async def request_email_otp_challenge(
    payload: EmailOtpChallengeRequest, request: Request
) -> EmailOtpChallengeResponse:
    _require_local_bff()
    from edgemint.dev.email_otp import EmailOtpError, hydrate_local_accounts, request_email_otp

    await hydrate_local_accounts()
    try:
        issued = await run_in_threadpool(
            request_email_otp,
            payload.email,
            send=_try_send_otp,
            audience=_request_audience(request),
        )
    except EmailOtpError as exc:
        raise_auth_error(exc.code, status=exc.status, detail=exc.detail)
    return _challenge_response(issued)


def _challenge_response(issued: IssuedChallenge) -> EmailOtpChallengeResponse:
    expose = settings.otp_expose_dev_code and settings.environment in {"development", "test"}
    return EmailOtpChallengeResponse(
        challengeId=issued.challenge_id,
        expiresInSeconds=issued.expires_in_seconds,
        emailDispatched=issued.email_dispatched,
        devCode=issued.code if expose else None,
    )


@app.post("/auth/email-otp/verify", response_model=SessionResponse, tags=["auth"])
async def verify_email_otp_challenge(
    payload: EmailOtpVerifyRequest,
    request: Request,
    response: Response,
) -> SessionResponse:
    _require_local_bff()
    from edgemint.dev.email_otp import EmailOtpError, hydrate_local_accounts, verify_email_otp

    await hydrate_local_accounts()
    try:
        identity = verify_email_otp(
            payload.challengeId,
            payload.email,
            payload.code,
            audience=_request_audience(request),
        )
    except EmailOtpError as exc:
        raise_auth_error(exc.code, status=exc.status, detail=exc.detail)
    return await _issue_browser_session(
        response,
        request,
        principal_id=identity.principal_id,
        workspace_id=identity.workspace_id,
        details={"method": "email_otp"},
        role=identity.role,
        email=payload.email,
        audience=identity.audience,
    )


@app.post("/auth/email-password", response_model=SessionResponse, tags=["auth"])
async def login_with_email_password(
    payload: EmailPasswordRequest,
    request: Request,
    response: Response,
) -> SessionResponse:
    _require_local_bff()
    from edgemint.dev.email_otp import EmailOtpError, hydrate_local_accounts, verify_email_password

    await hydrate_local_accounts()
    try:
        identity = verify_email_password(
            payload.email, payload.password, audience=_request_audience(request)
        )
    except EmailOtpError as exc:
        raise_auth_error(exc.code, status=exc.status, detail=exc.detail)
    return await _issue_browser_session(
        response,
        request,
        principal_id=identity.principal_id,
        workspace_id=identity.workspace_id,
        details={"method": "email_password"},
        role=identity.role,
        email=payload.email,
        audience=identity.audience,
    )


@app.post(
    "/auth/email-signup",
    response_model=EmailOtpChallengeResponse,
    response_model_exclude_none=True,
    status_code=202,
    tags=["auth"],
)
async def signup_with_email(
    payload: EmailOtpChallengeRequest, request: Request
) -> EmailOtpChallengeResponse:
    """Email a confirmation code. The password is set after the code, by ``/auth/email-signup/complete``."""
    _require_local_bff()
    from edgemint.dev.email_otp import EmailOtpError, hydrate_local_accounts, request_signup_otp

    await hydrate_local_accounts()
    try:
        issued = await run_in_threadpool(
            request_signup_otp,
            payload.email,
            audience=_request_audience(request),
            send=lambda recipient, code: _try_send_otp(recipient, code, "signup"),
        )
    except EmailOtpError as exc:
        raise_auth_error(exc.code, status=exc.status, detail=exc.detail)
    return _challenge_response(issued)


@app.post("/auth/email-signup/verify", response_model=SignupGrantResponse, tags=["auth"])
async def verify_email_signup(payload: EmailOtpVerifyRequest, request: Request) -> SignupGrantResponse:
    _require_local_bff()
    from edgemint.dev.email_otp import EmailOtpError, hydrate_local_accounts, verify_signup_otp

    await hydrate_local_accounts()
    try:
        grant = verify_signup_otp(
            payload.challengeId,
            payload.email,
            payload.code,
            audience=_request_audience(request),
        )
    except EmailOtpError as exc:
        raise_auth_error(exc.code, status=exc.status, detail=exc.detail)
    return SignupGrantResponse(signupToken=grant.token, expiresInSeconds=grant.expires_in_seconds)


@app.post("/auth/email-signup/complete", response_model=SessionResponse, status_code=201, tags=["auth"])
async def complete_email_signup(
    payload: EmailSignupCompleteRequest,
    request: Request,
    response: Response,
) -> SessionResponse:
    _require_local_bff()
    from edgemint.dev.email_otp import (
        EmailOtpError,
        complete_signup,
        forget_local_account,
        hydrate_local_accounts,
        normalize_email,
        persist_local_account,
    )

    await hydrate_local_accounts()
    try:
        identity = complete_signup(
            payload.email,
            payload.signupToken,
            payload.password,
            audience=_request_audience(request),
        )
    except EmailOtpError as exc:
        raise_auth_error(exc.code, status=exc.status, detail=exc.detail)
    normalized = normalize_email(payload.email)
    try:
        await persist_local_account(identity, normalized)
    except Exception:
        forget_local_account(normalized)
        raise HTTPException(503, "LOCAL_SIGNUP_UNAVAILABLE") from None
    return await _issue_browser_session(
        response,
        request,
        principal_id=identity.principal_id,
        workspace_id=identity.workspace_id,
        details={"method": "email_signup"},
        role=identity.role,
        email=normalized,
        audience=identity.audience,
    )


@app.post(
    "/auth/email-password/reset",
    response_model=EmailOtpChallengeResponse,
    response_model_exclude_none=True,
    status_code=202,
    tags=["auth"],
)
async def request_email_password_reset(
    payload: EmailOtpChallengeRequest, request: Request
) -> EmailOtpChallengeResponse:
    """Email a reset code. The new password is set by ``/auth/email-password/reset/complete``."""
    _require_local_bff()
    from edgemint.dev.email_otp import EmailOtpError, hydrate_local_accounts, request_password_reset_otp

    await hydrate_local_accounts()
    try:
        issued = await run_in_threadpool(
            request_password_reset_otp,
            payload.email,
            audience=_request_audience(request),
            send=lambda recipient, code: _try_send_otp(recipient, code, "reset"),
        )
    except EmailOtpError as exc:
        raise_auth_error(exc.code, status=exc.status, detail=exc.detail)
    return _challenge_response(issued)


@app.post("/auth/email-password/reset/verify", response_model=PasswordResetGrantResponse, tags=["auth"])
async def verify_email_password_reset(
    payload: EmailOtpVerifyRequest, request: Request
) -> PasswordResetGrantResponse:
    _require_local_bff()
    from edgemint.dev.email_otp import EmailOtpError, hydrate_local_accounts, verify_password_reset_otp

    await hydrate_local_accounts()
    try:
        grant = verify_password_reset_otp(
            payload.challengeId,
            payload.email,
            payload.code,
            audience=_request_audience(request),
        )
    except EmailOtpError as exc:
        raise_auth_error(exc.code, status=exc.status, detail=exc.detail)
    return PasswordResetGrantResponse(resetToken=grant.token, expiresInSeconds=grant.expires_in_seconds)


@app.post("/auth/email-password/reset/complete", response_model=SessionResponse, tags=["auth"])
async def complete_email_password_reset(
    payload: PasswordResetCompleteRequest,
    request: Request,
    response: Response,
) -> SessionResponse:
    _require_local_bff()
    from edgemint.dev.email_otp import (
        EmailOtpError,
        complete_password_reset,
        hydrate_local_accounts,
        normalize_email,
        password_hash_of,
        persist_local_password,
        revert_local_password,
    )

    await hydrate_local_accounts()
    try:
        normalized = normalize_email(payload.email)
        previous = password_hash_of(normalized)
        identity = complete_password_reset(
            normalized,
            payload.resetToken,
            payload.password,
            audience=_request_audience(request),
        )
    except EmailOtpError as exc:
        raise_auth_error(exc.code, status=exc.status, detail=exc.detail)
    try:
        await persist_local_password(normalized)
    except Exception:
        if previous is not None:
            revert_local_password(normalized, previous)
        raise HTTPException(503, "LOCAL_PASSWORD_RESET_UNAVAILABLE") from None
    return await _issue_browser_session(
        response,
        request,
        principal_id=identity.principal_id,
        workspace_id=identity.workspace_id,
        details={"method": "email_password_reset"},
        role=identity.role,
        email=normalized,
        audience=identity.audience,
    )


@app.post("/auth/operations-handoff", response_model=OperationsHandoffResponse, tags=["auth"])
async def create_operations_handoff(request: Request) -> OperationsHandoffResponse:
    """Mint a one-time code so the operations portal can adopt an admin after customer login."""
    _require_local_bff()
    from edgemint.dev.email_otp import audience_for_principal, email_for_principal, hydrate_local_accounts
    from edgemint.operations.admin_handoff import issue_admin_handoff

    await hydrate_local_accounts()

    session_token = BrowserSessionStore.read_session_cookie(
        request.cookies, environment=settings.environment
    )
    if not session_token:
        raise_auth_error("AUTH_INVALID_CREDENTIAL")
    async with transaction(isolation="READ COMMITTED") as connection:
        record = await session_store.load_by_token(connection, session_token=session_token)
        if record is None or not record.is_active():
            raise_auth_error("AUTH_SESSION_REVOKED")
        audience = effective_session_audience(record.audience, audience_for_principal(record.principal_id))
        if audience != PORTAL_AUDIENCE:
            raise_auth_error(
                ACCOUNT_AUDIENCE_MISMATCH, status=403, detail="app accounts cannot open the admin panel"
            )
        email = email_for_principal(record.principal_id)
    # Same decision as sign-in. A failed admin-table query must not 500 after the
    # portal already told this account it may open the console.
    role = await _operations_admin_role(email)
    if email is None or role is None:
        raise_auth_error("AUTH_SCOPE_REQUIRED", status=403, detail="not an operations admin")
    code, expires_in = issue_admin_handoff(email=email, role=role, settings=settings)
    return OperationsHandoffResponse(handoffCode=code, expiresInSeconds=expires_in, role=role)


@app.get("/auth/sessions/current", response_model=SessionResponse, tags=["auth"])
async def current_browser_session(request: Request, response: Response) -> SessionResponse:
    """Return the cookie session so a portal refresh can stay signed in."""
    from edgemint.dev.email_otp import email_for_principal, role_for_principal
    from edgemint.dev.portal_api import require_dev_portal_session

    record = await require_dev_portal_session(request, response)
    email = email_for_principal(record.principal_id)
    admin_role = await _operations_admin_role(email)
    return SessionResponse(
        sessionPublicId=record.public_id,
        workspaceId=record.workspace_id,
        authorizationGeneration=record.authorization_generation,
        expiresAt=record.absolute_expires_at,
        role=role_for_principal(record.principal_id),
        operationsAdmin=admin_role is not None,
    )


@app.post("/auth/sessions/renew", response_model=SessionResponse, tags=["auth"])
async def renew_browser_session(request: Request, response: Response) -> SessionResponse:
    """Slide a worker sign-in to a fresh month. The customer portal does not call this."""
    if request.headers.get(WORKER_CLIENT_HEADER, "").strip().lower() != "worker":
        raise_auth_error("AUTH_INVALID_CREDENTIAL")
    session_token = BrowserSessionStore.read_session_cookie(
        request.cookies, environment=settings.environment
    )
    if not session_token:
        raise_auth_error("AUTH_INVALID_CREDENTIAL")
    absolute_ttl, idle_ttl = browser_session_ttl(
        "worker",
        settings_ttl_seconds=settings.worker_session_ttl_seconds,
    )
    async with transaction() as connection:
        record = await session_store.load_by_token(connection, session_token=session_token)
        if record is None or not record.is_active():
            raise_auth_error("AUTH_SESSION_REVOKED")
        if record.audience == PORTAL_AUDIENCE:
            raise_auth_error(
                ACCOUNT_AUDIENCE_MISMATCH, status=403, detail="portal sessions cannot be renewed by the app"
            )
        absolute_expires_at, _idle_expires_at = await session_store.slide_expiry(
            connection,
            session_id=record.session_id,
            absolute_ttl=absolute_ttl,
            idle_ttl=idle_ttl,
        )
        await write_audit_event(
            connection,
            workspace_id=record.workspace_id,
            actor_id=str(record.principal_id),
            action="auth.session.renewed",
            resource_type="browser_session",
            resource_id=record.public_id,
            details={"client": "worker"},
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
    return SessionResponse(
        sessionPublicId=record.public_id,
        workspaceId=record.workspace_id,
        authorizationGeneration=record.authorization_generation,
        expiresAt=absolute_expires_at,
        role="customer",
    )


@app.post("/auth/sessions/logout", tags=["auth"])
async def logout_session(
    request: Request,
    response: Response,
    csrf_token: str | None = Header(default=None, alias=BrowserSessionStore.CSRF_HEADER),
) -> dict[str, str]:
    session_token = BrowserSessionStore.read_session_cookie(
        request.cookies, environment=settings.environment
    )
    if not session_token:
        raise_auth_error("AUTH_INVALID_CREDENTIAL")
    async with transaction() as connection:
        record = await session_store.load_by_token(connection, session_token=session_token)
        if record is None or not record.is_active():
            raise_auth_error("AUTH_SESSION_REVOKED")
        await session_store.revoke(connection, session_id=record.session_id, reason="logout")
        await write_audit_event(
            connection,
            workspace_id=record.workspace_id,
            actor_id=str(record.principal_id),
            action="auth.session.revoked",
            resource_type="browser_session",
            resource_id=record.public_id,
            details={"reason": "logout"},
        )
    response.delete_cookie(
        BrowserSessionStore.cookie_name(environment=settings.environment),
        path="/",
    )
    return {"status": "revoked"}


@app.post("/v1/payments/stripe/webhook", tags=["payments"])
async def stripe_webhook(request: Request) -> dict[str, bool]:
    """Stripe calls this with a signed event. A paid Checkout Session credits the paid wallet once."""
    import asyncio

    from edgemint.billing.stripe_checkout import PaymentError, handle_webhook

    payload = await request.body()
    try:
        outcome = await asyncio.to_thread(handle_webhook, payload, request.headers.get("Stripe-Signature"))
    except PaymentError as exc:
        raise HTTPException(exc.status, exc.code) from exc
    return {"received": True, "handled": outcome.handled, "credited": outcome.credited}


@app.post("/auth/delegated-token", response_model=DelegatedTokenResponse, tags=["auth"])
async def issue_delegated_token(request: Request) -> DelegatedTokenResponse:
    session_token = BrowserSessionStore.read_session_cookie(
        request.cookies, environment=settings.environment
    )
    if not session_token:
        raise_auth_error("AUTH_INVALID_CREDENTIAL")
    async with transaction() as connection:
        record = await session_store.load_by_token(connection, session_token=session_token)
        if record is None or not record.is_active():
            raise_auth_error("AUTH_SESSION_REVOKED")
        auth = AuthorizationContext(
            principal=PrincipalContext(
                principal_id=record.principal_id,
                subject=str(record.principal_id),
                kind=PrincipalKind.USER,
                permissions=frozenset({"customer.tasks:read", "customer.tasks:write"}),
            ),
            workspace_id=record.workspace_id,
            authorization_generation=record.authorization_generation,
            session_id=record.session_id,
            request_id=request_trace_id(request),
        )
        token = token_service.issue(auth=auth)
    return DelegatedTokenResponse(accessToken=token, expiresInSeconds=120)


@app.get("/auth/health", tags=["auth"])
async def auth_health() -> dict[str, str]:
    bff = "enabled" if settings.environment in {"development", "test"} else "oidc-required"
    return {"status": "ready", "bff": bff}


@app.websocket("/events/v1")
async def browser_events_proxy(websocket: WebSocket) -> None:
    """Public browser WebSocket edge. Validates BFF session and rejects direct credential frames."""
    origin = websocket.headers.get("origin")
    if settings.environment not in {"development", "test"} and not origin:
        await websocket.close(code=1008, reason="ORIGIN_REQUIRED")
        return

    session_token = BrowserSessionStore.read_session_cookie(
        websocket.cookies, environment=settings.environment
    )
    if not session_token and settings.environment in {"development", "test"}:
        authorization = websocket.headers.get("authorization", "")
        if authorization.startswith("Bearer "):
            await websocket.accept(subprotocol="edgemint.events.v1")
            await websocket.send_json(
                {
                    "type": "error",
                    "requestId": public_id("req"),
                    "code": "DELEGATED_PROXY_NOT_CONFIGURED",
                    "message": "Configure relay upstream for development bearer proxying",
                    "retryable": False,
                }
            )
            await websocket.close(code=1013, reason="RELAY_UPSTREAM_NOT_CONFIGURED")
            return

    if not session_token:
        await websocket.close(code=1008, reason="SESSION_REQUIRED")
        return

    async with transaction() as connection:
        record = await session_store.load_by_token(connection, session_token=session_token)
        if record is None or not record.is_active():
            await websocket.close(code=1008, reason="SESSION_REVOKED")
            return
        auth = AuthorizationContext(
            principal=PrincipalContext(
                principal_id=record.principal_id,
                subject=str(record.principal_id),
                kind=PrincipalKind.USER,
                permissions=frozenset({"customer.events:read"}),
            ),
            workspace_id=record.workspace_id,
            authorization_generation=record.authorization_generation,
            session_id=record.session_id,
        )
        delegated = token_service.issue(auth=auth, audience="edgemint-event-relay")

    offered = websocket.headers.get("sec-websocket-protocol", "")
    if "edgemint.events.v1" not in {item.strip() for item in offered.split(",")}:
        await websocket.close(code=1002, reason="SUBPROTOCOL_REQUIRED")
        return

    await websocket.accept(subprotocol="edgemint.events.v1")
    try:
        while True:
            frame = await websocket.receive_json()
            if frame.get("type") == "hello" and "authorization" in frame:
                await websocket.send_json(
                    {
                        "type": "error",
                        "requestId": frame.get("requestId", public_id("req")),
                        "code": "CREDENTIALS_IN_FRAME_FORBIDDEN",
                        "message": "Credentials must not appear in WebSocket frames",
                        "retryable": False,
                    }
                )
                continue
            if frame.get("type") == "hello":
                frame["_delegatedTokenIssued"] = True
                frame["_tokenAudience"] = "edgemint-event-relay"
                await websocket.send_json(
                    {
                        "type": "welcome",
                        "requestId": frame.get("requestId", public_id("req")),
                        "connectionId": "bff-proxy",
                        "resumeToken": delegated[:16],
                        "heartbeatSeconds": settings.websocket_heartbeat_seconds,
                        "maxInFlight": settings.websocket_max_in_flight,
                    }
                )
                continue
            await websocket.send_json(
                {
                    "type": "error",
                    "requestId": frame.get("requestId", public_id("req")),
                    "code": "BFF_PROXY_FRAME_BUFFERED",
                    "message": "Full relay proxy requires upstream websocket wiring",
                    "retryable": True,
                }
            )
    except WebSocketDisconnect:
        return
