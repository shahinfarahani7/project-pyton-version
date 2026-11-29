from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from edgemint.building_blocks.settings import get_settings
from edgemint.operations import auth as auth_module
from edgemint.operations.admin_handoff import (
    AdminHandoff,
    issue_admin_handoff,
    redeem_admin_handoff,
    reset_admin_handoffs,
)
from edgemint.services import operations as operations_module
from edgemint.services.operations import app
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def _clean_handoffs() -> Iterator[None]:
    reset_admin_handoffs()
    yield
    reset_admin_handoffs()


def test_handoff_round_trip() -> None:
    code, ttl = issue_admin_handoff(email="boss@example.com", role="operator.approver")
    assert ttl > 0
    handoff = redeem_admin_handoff(code)
    assert handoff.email == "boss@example.com"
    assert handoff.role == "operator.approver"
    # Verification is stateless; single use is enforced by consume_admin_handoff at login.
    again = redeem_admin_handoff(code)
    assert again.email == handoff.email
    with pytest.raises(ValueError):
        redeem_admin_handoff("not-a-valid-token")


@pytest.fixture
def handoff_api(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    monkeypatch.setenv("EDGEMINT_ENVIRONMENT", "test")
    get_settings.cache_clear()
    state: dict[str, Any] = {"redeemed": set()}

    @asynccontextmanager
    async def fake_transaction(**_: Any) -> AsyncIterator[object]:
        yield object()

    async def fake_consume(_conn: object, handoff: AdminHandoff) -> bool:
        if handoff.jti in state["redeemed"]:
            return False
        state["redeemed"].add(handoff.jti)
        return True

    async def fake_current_role(_email: str) -> str | None:
        return state.get("current_role", "operator.break_glass")

    monkeypatch.setattr(operations_module, "transaction", fake_transaction)
    monkeypatch.setattr(operations_module, "consume_admin_handoff", fake_consume)
    monkeypatch.setattr(auth_module, "current_admin_role", fake_current_role)
    yield state
    get_settings.cache_clear()


def test_handoff_code_cannot_be_redeemed_twice(handoff_api: dict[str, Any]) -> None:
    code, _ = issue_admin_handoff(email="boss@example.com", role="operator.break_glass")
    first = TestClient(app).post("/internal/operations/session:handoff", json={"handoffCode": code})
    assert first.status_code == 201
    replay = TestClient(app).post("/internal/operations/session:handoff", json={"handoffCode": code})
    assert replay.status_code == 401
    assert replay.json()["code"] == "HANDOFF_INVALID"


def test_handoff_token_without_jti_is_rejected() -> None:
    import jwt

    token = jwt.encode(
        {
            "iss": "edgemint-local",
            "aud": "edgemint-operations-handoff",
            "sub": "boss@example.com",
            "role": "operator.approver",
            "exp": 4_102_444_800,
        },
        "edgemint-development-signing-secret",
        algorithm="HS256",
    )
    with pytest.raises(ValueError):
        redeem_admin_handoff(token)


def test_handoff_login_issues_operator_session(handoff_api: dict[str, Any]) -> None:
    code, _ = issue_admin_handoff(email="boss@example.com", role="operator.break_glass")
    client = TestClient(app)
    response = client.post(
        "/internal/operations/session:handoff",
        json={"handoffCode": code},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["operatorId"] == "boss@example.com"
    assert body["role"] == "operator.break_glass"
    assert client.get("/internal/operations/views/workers").status_code == 200


def test_invalid_handoff_is_rejected(handoff_api: dict[str, Any]) -> None:
    client = TestClient(app)
    response = client.post(
        "/internal/operations/session:handoff",
        json={"handoffCode": "missing"},
    )
    assert response.status_code == 401
    assert response.json()["code"] == "HANDOFF_INVALID"
