"""Admin FIBON grants and platform settings in the operations API."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from edgemint.billing import app_fibon, platform_settings
from edgemint.billing.customer_fibon_store import memory_store
from edgemint.building_blocks.settings import get_settings
from edgemint.operations import fibon_admin
from edgemint.services import operations as operations_module
from edgemint.services.operations import app
from fastapi.testclient import TestClient

WORKSPACE = UUID(int=81)
APP_PRINCIPAL = UUID(int=82)
KEY = "grant-idempotency-0001"


@pytest.fixture
def ops(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    state: dict[str, Any] = {"app_grants": {}}
    monkeypatch.setenv("EDGEMINT_ENVIRONMENT", "test")
    get_settings.cache_clear()

    @asynccontextmanager
    async def fake_transaction(**_: Any) -> AsyncIterator[object]:
        yield object()

    async def fake_portal_exists(_conn: object, workspace_id: object) -> bool:
        return workspace_id == WORKSPACE

    async def fake_is_app(_conn: object, principal_id: UUID) -> bool:
        return principal_id == APP_PRINCIPAL

    async def fake_app_grant(_conn: object, **kwargs: Any) -> tuple[dict[str, Any], bool]:
        key = kwargs["idempotency_key"]
        if key in state["app_grants"]:
            return state["app_grants"][key], False
        row = {"id": "grant-1", "amountAtomic": kwargs["amount_atomic"], "reason": kwargs["reason"]}
        state["app_grants"][key] = row
        return row, True

    monkeypatch.setattr(operations_module, "transaction", fake_transaction)
    monkeypatch.setattr(fibon_admin, "portal_workspace_exists", fake_portal_exists)
    monkeypatch.setattr(app_fibon, "is_app_account", fake_is_app)
    monkeypatch.setattr(app_fibon, "grant_app_fibon", fake_app_grant)
    yield state
    get_settings.cache_clear()


def _login(client: TestClient, role: str = "operator.approver") -> str:
    response = client.post(
        "/internal/operations/session:dev-login",
        json={"operatorId": "boss@example.com", "role": role},
    )
    assert response.status_code == 201
    return response.headers["X-CSRF-Token"]


def _paid() -> int:
    return memory_store.balance(WORKSPACE, monthly_allowance=None, now=datetime.now(tz=UTC)).paid_available


def test_portal_grant_credits_the_paid_wallet_once_per_idempotency_key(ops: dict[str, Any]) -> None:
    client = TestClient(app)
    csrf = _login(client)
    headers = {"X-CSRF-Token": csrf, "Idempotency-Key": KEY}
    body = {"amountFibon": 250, "reason": "support credit"}
    first = client.post(
        f"/internal/operations/portal-users/{WORKSPACE}/fibon-grants", headers=headers, json=body
    )
    assert first.status_code == 201, first.text
    assert first.json()["amountAtomic"] == 2_500_000
    replay = client.post(
        f"/internal/operations/portal-users/{WORKSPACE}/fibon-grants", headers=headers, json=body
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["created"] is False
    assert _paid() == 2_500_000


def test_grant_rejects_fractions_strings_missing_key_and_unknown_workspace(ops: dict[str, Any]) -> None:
    client = TestClient(app)
    csrf = _login(client)
    url = f"/internal/operations/portal-users/{WORKSPACE}/fibon-grants"
    headers = {"X-CSRF-Token": csrf, "Idempotency-Key": KEY}
    for amount in (1.5, "10", 0, -5, True):
        response = client.post(url, headers=headers, json={"amountFibon": amount, "reason": "x"})
        assert response.status_code == 422, (amount, response.text)
    no_key = client.post(url, headers={"X-CSRF-Token": csrf}, json={"amountFibon": 1, "reason": "x"})
    assert no_key.status_code == 400
    unknown = client.post(
        f"/internal/operations/portal-users/{UUID(int=999)}/fibon-grants",
        headers=headers,
        json={"amountFibon": 1, "reason": "x"},
    )
    assert unknown.status_code == 404
    assert _paid() == 0


def test_grant_above_the_configured_maximum_is_forbidden(ops: dict[str, Any]) -> None:
    platform_settings.apply_update(
        {"max_grant_atomic": 1_000_000}, actor="ops@example.com", mfa_verified=True
    )
    client = TestClient(app)
    csrf = _login(client)
    response = client.post(
        f"/internal/operations/app-accounts/{APP_PRINCIPAL}/fibon-grants",
        headers={"X-CSRF-Token": csrf, "Idempotency-Key": KEY},
        json={"amountFibon": 101, "reason": "too much"},
    )
    assert response.status_code == 403
    assert response.json()["code"] == "GRANT_LIMIT_EXCEEDED"
    assert ops["app_grants"] == {}


def test_app_account_grant_is_recorded(ops: dict[str, Any]) -> None:
    client = TestClient(app)
    csrf = _login(client)
    response = client.post(
        f"/internal/operations/app-accounts/{APP_PRINCIPAL}/fibon-grants",
        headers={"X-CSRF-Token": csrf, "Idempotency-Key": KEY},
        json={"amountFibon": 30, "reason": "bonus"},
    )
    assert response.status_code == 201, response.text
    assert ops["app_grants"][KEY]["amountAtomic"] == 300_000
    missing = client.post(
        f"/internal/operations/app-accounts/{UUID(int=998)}/fibon-grants",
        headers={"X-CSRF-Token": csrf, "Idempotency-Key": "grant-idempotency-0002"},
        json={"amountFibon": 30, "reason": "bonus"},
    )
    assert missing.status_code == 404


def test_readonly_operator_can_read_settings_but_not_grant_or_change_them(ops: dict[str, Any]) -> None:
    client = TestClient(app)
    csrf = _login(client, role="operator.readonly")
    listed = client.get("/internal/operations/settings")
    assert listed.status_code == 200, listed.text
    assert listed.json()["settings"]["taskPriceAtomic"] == 400_000
    changed = client.put(
        "/internal/operations/settings", headers={"X-CSRF-Token": csrf}, json={"taskRewardAtomic": 200_000}
    )
    assert changed.status_code == 403
    grant = client.post(
        f"/internal/operations/portal-users/{WORKSPACE}/fibon-grants",
        headers={"X-CSRF-Token": csrf, "Idempotency-Key": KEY},
        json={"amountFibon": 1, "reason": "x"},
    )
    assert grant.status_code == 403
    assert platform_settings.current_settings().task_reward_atomic == 300_000
    assert _paid() == 0


def test_settings_update_validates_and_never_returns_secrets(
    ops: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from cryptography.fernet import Fernet

    monkeypatch.setenv("EDGEMINT_SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    get_settings.cache_clear()
    client = TestClient(app)
    csrf = _login(client)
    headers = {"X-CSRF-Token": csrf}
    too_high = client.put(
        "/internal/operations/settings", headers=headers, json={"taskRewardAtomic": 500_000}
    )
    assert too_high.status_code == 422
    unknown = client.put("/internal/operations/settings", headers=headers, json={"freeMoney": 1})
    assert unknown.status_code == 422
    saved = client.put(
        "/internal/operations/settings",
        headers=headers,
        json={"stripeSecretKey": "fake-live-secret-4321", "fibonPriceMicroUsd": 20_000},
    )
    assert saved.status_code == 200, saved.text
    assert "fake-live-secret-4321" not in saved.text
    assert saved.json()["settings"]["stripeSecretKey"] == {"configured": True, "last4": "4321"}
    assert saved.json()["settings"]["fibonPriceMicroUsd"] == 20_000
