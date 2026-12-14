"""App (phone) and portal accounts are separate: each side rejects the other's sessions."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from edgemint.building_blocks.settings import Settings
from edgemint.dev import email_otp, portal_api
from edgemint.security.account_audience import audience_from_client_header, effective_session_audience
from edgemint.security.tokens import BrowserSessionRecord, BrowserSessionStore
from edgemint.services import api_gateway
from fastapi.testclient import TestClient

pytestmark = pytest.mark.filterwarnings("ignore::jwt.InsecureKeyLengthWarning")
TOKEN = "audience-session-token"  # noqa: S105


def _record(principal_id: UUID, workspace_id: UUID, audience: str | None) -> BrowserSessionRecord:
    now = datetime.now(UTC)
    return BrowserSessionRecord(
        session_id=UUID(int=5),
        public_id="ses_audience",
        principal_id=principal_id,
        workspace_id=workspace_id,
        authorization_generation=1,
        risk_state="normal",
        revoked=False,
        absolute_expires_at=now + timedelta(hours=1),
        idle_expires_at=now + timedelta(minutes=30),
        audience=audience,
    )


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    email_otp.reset_email_otp_challenges()
    state: dict[str, Any] = {}
    settings = Settings(_env_file=None, environment="test", jwt_signing_secret="x" * 32)
    monkeypatch.setattr(api_gateway, "settings", settings)
    monkeypatch.setattr(portal_api, "get_settings", lambda: settings)

    @asynccontextmanager
    async def fake_transaction(**_: Any) -> AsyncIterator[object]:
        yield object()

    async def fake_load(self: BrowserSessionStore, _conn: object, *, session_token: str) -> Any:
        return state.get("record") if session_token == TOKEN else None

    async def fake_slide(self: BrowserSessionStore, _conn: object, **_: Any) -> None:
        return None

    async def hydrate() -> None:
        return None

    monkeypatch.setattr(api_gateway, "transaction", fake_transaction)
    monkeypatch.setattr(portal_api, "transaction", fake_transaction)
    monkeypatch.setattr(BrowserSessionStore, "load_by_token", fake_load)
    monkeypatch.setattr(BrowserSessionStore, "slide_expiry", fake_slide)
    monkeypatch.setattr(email_otp, "hydrate_local_accounts", hydrate)
    yield state
    email_otp.reset_email_otp_challenges()


def _client() -> TestClient:
    client = TestClient(api_gateway.app)
    client.cookies.set(BrowserSessionStore.DEV_SESSION_COOKIE, TOKEN)
    return client


def test_client_header_selects_the_audience() -> None:
    assert audience_from_client_header("worker") == "app"
    assert audience_from_client_header(" Worker ") == "app"
    assert audience_from_client_header(None) == "portal"
    assert audience_from_client_header("browser") == "portal"
    assert effective_session_audience(None, "app") == "app"
    assert effective_session_audience("portal", "app") == "app"
    assert effective_session_audience("portal", None) == "portal"


def test_customer_portal_routes_reject_an_app_session(gateway: dict[str, Any]) -> None:
    identity = email_otp.register_local_account("phone-only@example.com", "phone-password", audience="app")
    gateway["record"] = _record(identity.principal_id, identity.workspace_id, "app")
    response = _client().get("/v1/me")
    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == "ACCOUNT_AUDIENCE_MISMATCH"


def test_legacy_session_of_an_app_account_is_rejected_by_the_portal(gateway: dict[str, Any]) -> None:
    identity = email_otp.register_local_account("legacy-phone@example.com", "phone-password", audience="app")
    gateway["record"] = _record(identity.principal_id, identity.workspace_id, None)
    response = _client().get(f"/v1/workspaces/{identity.workspace_id}/credit-balance")
    assert response.status_code == 403, response.text


def test_customer_portal_accepts_a_portal_session(gateway: dict[str, Any]) -> None:
    identity = email_otp.register_local_account("portal-user@example.com", "portal-password")
    gateway["record"] = _record(identity.principal_id, identity.workspace_id, "portal")
    response = _client().get(f"/v1/workspaces/{identity.workspace_id}/credit-balance")
    assert response.status_code == 200, response.text
    assert response.json()["paidAvailableFibonAtomic"] == 0


def test_admin_handoff_uses_the_development_admin_when_the_admin_tables_fail(
    gateway: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sign-in already treats a failed admin-table query as the env admin list. Handoff must too."""
    from edgemint.dev.fixtures import DEV_PRINCIPAL_ID, DEV_WORKSPACE_PRIMARY
    from edgemint.operations import portal_admin

    monkeypatch.setattr(
        api_gateway,
        "settings",
        Settings(_env_file=None, environment="development", jwt_signing_secret="x" * 32),
    )
    gateway["record"] = _record(DEV_PRINCIPAL_ID, DEV_WORKSPACE_PRIMARY, "portal")

    async def broken_admin_tables(*_args: object, **_kwargs: object) -> str:
        raise RuntimeError("undefined table public.operations_admin_revocations")

    monkeypatch.setattr(portal_admin, "resolve_admin_role", broken_admin_tables)
    response = _client().post("/auth/operations-handoff")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["role"] == "operator.approver"
    assert body["handoffCode"]


def test_admin_handoff_rejects_an_app_account(gateway: dict[str, Any]) -> None:
    identity = email_otp.register_local_account("phone-admin@example.com", "phone-password", audience="app")
    gateway["record"] = _record(identity.principal_id, identity.workspace_id, "app")
    response = _client().post("/auth/operations-handoff")
    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == "ACCOUNT_AUDIENCE_MISMATCH"


def test_wallet_minting_route_is_gone(gateway: dict[str, Any]) -> None:
    identity = email_otp.register_local_account("no-mint@example.com", "portal-password")
    gateway["record"] = _record(identity.principal_id, identity.workspace_id, "portal")
    response = _client().post(
        f"/v1/workspaces/{identity.workspace_id}/wallets",
        json={"name": "Free money", "amountFibonAtomic": 10_000},
    )
    assert response.status_code == 405, response.text
