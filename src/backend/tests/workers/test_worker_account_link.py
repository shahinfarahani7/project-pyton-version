"""POST /v1/worker/account-link links the phone to the signed-in app account."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from edgemint.billing import app_fibon
from edgemint.building_blocks.settings import get_settings
from edgemint.security.tokens import BrowserSessionRecord, BrowserSessionStore
from edgemint.services import worker_registry
from fastapi.testclient import TestClient

APP_PRINCIPAL = UUID(int=91)
SESSION_TOKEN = "app-session-token"  # noqa: S105


@dataclass
class _WorkerSession:
    device_public_id: str = "dev_phone_1"


def _record(audience: str | None = "app") -> BrowserSessionRecord:
    now = datetime.now(UTC)
    return BrowserSessionRecord(
        session_id=UUID(int=1),
        public_id="ses_app",
        principal_id=APP_PRINCIPAL,
        workspace_id=UUID(int=2),
        authorization_generation=1,
        risk_state="normal",
        revoked=False,
        absolute_expires_at=now + timedelta(hours=1),
        idle_expires_at=now + timedelta(minutes=30),
        audience=audience,
    )


@pytest.fixture
def link_api(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    state: dict[str, Any] = {"record": _record(), "app_accounts": {APP_PRINCIPAL}, "links": []}
    monkeypatch.setenv("EDGEMINT_ENVIRONMENT", "test")
    get_settings.cache_clear()

    @asynccontextmanager
    async def fake_transaction(**_: Any) -> AsyncIterator[object]:
        yield object()

    async def fake_resolve(_conn: object, *, access_token: str, **_: Any) -> _WorkerSession:
        if access_token != "worker-token":  # noqa: S105
            from edgemint.workers.errors import worker_error

            raise worker_error("AUTH_INVALID_CREDENTIAL")
        return _WorkerSession()

    async def fake_load(self: BrowserSessionStore, _conn: object, *, session_token: str) -> Any:
        return state["record"] if session_token == SESSION_TOKEN else None

    async def fake_is_app(_conn: object, principal_id: UUID) -> bool:
        return principal_id in state["app_accounts"]

    async def fake_link(_conn: object, *, device_public_id: str, principal_id: UUID) -> bool:
        state["links"].append((device_public_id, principal_id))
        return True

    async def fake_balance(_conn: object, principal_id: UUID) -> dict[str, Any]:
        return {"linked": True, "points": 900_000, "taskCreditsAtomic": 600_000, "grantsAtomic": 300_000}

    monkeypatch.setattr(worker_registry, "transaction", fake_transaction)
    monkeypatch.setattr(worker_registry, "resolve_worker_session", fake_resolve)
    monkeypatch.setattr(BrowserSessionStore, "load_by_token", fake_load)
    monkeypatch.setattr(app_fibon, "is_app_account", fake_is_app)
    monkeypatch.setattr(app_fibon, "link_device", fake_link)
    monkeypatch.setattr(app_fibon, "account_balance", fake_balance)
    yield state
    get_settings.cache_clear()


def _post(*, cookie: bool = True, bearer: str = "worker-token") -> Any:
    client = TestClient(worker_registry.app)
    if cookie:
        client.cookies.set(BrowserSessionStore.DEV_SESSION_COOKIE, SESSION_TOKEN)
    return client.post("/v1/worker/account-link", headers={"Authorization": f"Bearer {bearer}"})


def test_link_moves_the_phone_to_the_signed_in_app_account(link_api: dict[str, Any]) -> None:
    response = _post()
    assert response.status_code == 200, response.text
    assert response.json()["account"]["points"] == 900_000
    assert "email" not in response.text
    assert link_api["links"] == [("dev_phone_1", APP_PRINCIPAL)]


def test_link_needs_both_the_worker_token_and_the_app_session(link_api: dict[str, Any]) -> None:
    assert _post(cookie=False).status_code == 401
    assert _post(bearer="stolen").status_code == 401
    assert link_api["links"] == []


def test_portal_account_cannot_link_a_phone(link_api: dict[str, Any]) -> None:
    link_api["record"] = _record(audience="portal")
    assert _post().status_code == 403
    link_api["record"] = _record(audience=None)
    link_api["app_accounts"] = set()
    response = _post()
    assert response.status_code == 403
    assert response.json()["code"] == "ACCOUNT_AUDIENCE_MISMATCH"
    assert link_api["links"] == []
