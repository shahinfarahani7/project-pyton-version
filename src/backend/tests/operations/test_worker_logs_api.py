from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from edgemint.building_blocks.settings import get_settings
from edgemint.services import operations as operations_module
from edgemint.services.operations import app
from edgemint.workers.app_events import WorkerAppEventQuery, _query_filters
from fastapi.testclient import TestClient


@pytest.fixture
def logs_api(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    monkeypatch.setenv("EDGEMINT_ENVIRONMENT", "test")
    get_settings.cache_clear()
    state: dict[str, Any] = {}

    @asynccontextmanager
    async def fake_transaction(**_: Any) -> AsyncIterator[object]:
        yield object()

    async def fake_list(_conn: object, query: WorkerAppEventQuery) -> dict[str, Any]:
        state["query"] = query
        return {"items": [], "page": {"limit": query.limit, "hasMore": False, "nextBeforeId": None}}

    async def fake_summary(_conn: object, *, window: timedelta, phase: str | None) -> dict[str, Any]:
        state["window"] = window
        state["phase"] = phase
        return {"since": "2026-11-28T00:00:00+00:00", "totals": {}, "groups": [], "modelFunnel": {}}

    monkeypatch.setattr(operations_module, "transaction", fake_transaction)
    monkeypatch.setattr(operations_module, "list_worker_app_events", fake_list)
    monkeypatch.setattr(operations_module, "summarize_worker_app_events", fake_summary)
    yield state
    get_settings.cache_clear()


def _signed_in(role: str = "operator.readonly") -> TestClient:
    client = TestClient(app)
    response = client.post(
        "/internal/operations/session:dev-login",
        json={"operatorId": "op_logs", "role": role},
    )
    assert response.status_code == 201
    return client


def test_worker_logs_require_operator_session(logs_api: dict[str, Any]) -> None:
    assert TestClient(app).get("/internal/operations/worker-logs").status_code == 401
    assert TestClient(app).get("/internal/operations/worker-logs/summary").status_code == 401
    assert "query" not in logs_api


def test_worker_logs_passes_filters_to_query(logs_api: dict[str, Any]) -> None:
    response = _signed_in().get(
        "/internal/operations/worker-logs",
        params={
            "deviceId": "dev_abc",
            "level": "error",
            "phase": "model",
            "eventCode": "model.download.*",
            "limit": 25,
        },
    )
    assert response.status_code == 200
    query: WorkerAppEventQuery = logs_api["query"]
    assert (query.deviceId, query.level, query.phase, query.limit) == ("dev_abc", "error", "model", 25)


def test_worker_logs_rejects_bad_filters(logs_api: dict[str, Any]) -> None:
    client = _signed_in()
    assert client.get("/internal/operations/worker-logs", params={"level": "critical"}).status_code == 422
    assert client.get("/internal/operations/worker-logs", params={"limit": 5000}).status_code == 422
    bad_cursor = client.get("/internal/operations/worker-logs", params={"beforeId": "not-a-uuid"})
    assert bad_cursor.status_code == 422


def test_worker_logs_summary_windows(logs_api: dict[str, Any]) -> None:
    client = _signed_in()
    ok = client.get("/internal/operations/worker-logs/summary", params={"window": "7d", "phase": "MODEL"})
    assert ok.status_code == 200
    assert ok.json()["window"] == "7d"
    assert logs_api["window"] == timedelta(days=7)
    assert logs_api["phase"] == "MODEL"
    bad = client.get("/internal/operations/worker-logs/summary", params={"window": "1y"})
    assert bad.status_code == 422


def test_query_filters_bind_values_instead_of_interpolating() -> None:
    clauses, params = _query_filters(
        WorkerAppEventQuery(
            deviceId="dev_1'; DROP TABLE x;--",
            phase="model",
            eventCode="model.verify",
            errorCode="MODEL_INTEGRITY_SHA_MISMATCH",
            beforeId=UUID(int=7),
        )
    )
    joined = " ".join(clauses)
    assert "DROP TABLE" not in joined
    assert params["device_public_id"] == "dev_1'; DROP TABLE x;--"
    assert params["phase"] == "MODEL"
    assert params["event_code"] == "model.verify%"
    wildcard = _query_filters(WorkerAppEventQuery(eventCode="model.*.failed"))[1]
    assert wildcard["event_code"] == "model.%.failed"
