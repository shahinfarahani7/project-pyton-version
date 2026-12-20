"""Admin endpoints for the consensus test log and the 100-task experiment (permissions, audit, errors)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

import httpx
import pytest
from edgemint.building_blocks.settings import get_settings
from edgemint.operations import consensus_experiment_proxy as proxy
from edgemint.operations.consensus_logs import ConsensusLogQuery, _filters
from edgemint.operations.errors import OperationsServiceError
from edgemint.services import operations as operations_module
from edgemint.services.operations import app
from fastapi.testclient import TestClient

RUN = {"run": {"runId": "exp_1", "status": "running"}, "progress": {"total": 100}, "running": True}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    monkeypatch.setenv("EDGEMINT_ENVIRONMENT", "test")
    get_settings.cache_clear()
    state: dict[str, Any] = {"calls": [], "audit": []}

    @asynccontextmanager
    async def fake_transaction(**_: Any) -> AsyncIterator[object]:
        yield object()

    async def fake_list(_conn: object, query: ConsensusLogQuery) -> dict[str, Any]:
        state["query"] = query
        return {"items": [], "page": {"limit": query.limit, "hasMore": False, "nextBeforeId": None}}

    async def fake_summary(_conn: object, *, window: timedelta, run_id: str | None) -> dict[str, Any]:
        state["window"], state["run_id"] = window, run_id
        return {"totals": {}, "groups": []}

    async def fake_call(method: str, path: str, *, json: Any = None, params: Any = None) -> dict[str, Any]:
        state["calls"].append((method, path, json, params))
        if state.get("raise") is not None:
            raise state["raise"]
        return RUN

    def audit(**kwargs: Any) -> None:
        state["audit"].append(kwargs)

    monkeypatch.setattr(operations_module, "transaction", fake_transaction)
    monkeypatch.setattr(operations_module, "list_consensus_events", fake_list)
    monkeypatch.setattr(operations_module, "summarize_consensus_events", fake_summary)
    monkeypatch.setattr(operations_module, "call_experiment", fake_call)
    monkeypatch.setattr(operations_module.operations_service, "record_admin_change", audit)
    yield state
    get_settings.cache_clear()


def _signed_in(role: str) -> TestClient:
    client = TestClient(app)
    response = client.post("/internal/operations/session:dev-login", json={"operatorId": "op_exp", "role": role})
    assert response.status_code == 201
    client.headers["X-CSRF-Token"] = response.headers["X-CSRF-Token"]
    return client


START = "/internal/operations/consensus-experiment/start"
STOP = "/internal/operations/consensus-experiment/stop"


# Logs


def test_consensus_logs_need_a_session_and_pass_filters(api: dict[str, Any]) -> None:
    assert TestClient(app).get("/internal/operations/consensus-logs").status_code == 401
    response = _signed_in("operator.readonly").get(
        "/internal/operations/consensus-logs",
        params={"runId": "exp_1", "minLevel": "warn", "eventCode": "decision.*", "limit": 25},
    )
    assert response.status_code == 200
    query: ConsensusLogQuery = api["query"]
    assert (query.runId, query.minLevel, query.eventCode, query.limit) == ("exp_1", "warn", "decision.*", 25)


def test_consensus_logs_reject_bad_filters(api: dict[str, Any]) -> None:
    client = _signed_in("operator.readonly")
    assert client.get("/internal/operations/consensus-logs", params={"level": "critical"}).status_code == 422
    assert client.get("/internal/operations/consensus-logs", params={"limit": 5000}).status_code == 422
    assert client.get("/internal/operations/consensus-logs", params={"beforeId": "nope"}).status_code == 422


def test_consensus_log_summary_windows_and_run_filter(api: dict[str, Any]) -> None:
    client = _signed_in("operator.readonly")
    ok = client.get("/internal/operations/consensus-logs/summary", params={"window": "7d", "runId": "exp_1"})
    assert ok.status_code == 200 and ok.json()["window"] == "7d"
    assert api["window"] == timedelta(days=7) and api["run_id"] == "exp_1"
    assert client.get("/internal/operations/consensus-logs/summary", params={"window": "1y"}).status_code == 422


def test_log_filters_bind_values_instead_of_interpolating() -> None:
    clauses, params = _filters(
        ConsensusLogQuery(
            taskId="tsk_1'; DROP TABLE x;--",
            eventCode="decision.*",
            runId="exp_1",
            minLevel="warn",
            beforeId=None,
        )
    )
    assert "DROP TABLE" not in " ".join(clauses)
    assert params["task_id"] == "tsk_1'; DROP TABLE x;--"
    assert params["event_code"] == "decision.%"
    assert params["levels"] == ["warn", "error", "fatal"]
    assert "consensus_experiment_cases" in " ".join(clauses)  # a run filter also finds its tasks' events


# Experiment endpoints


def test_start_needs_the_approver_permission_and_is_audited(api: dict[str, Any]) -> None:
    assert TestClient(app).post(START, json={}).status_code == 401
    for role in ("operator.readonly", "operator.standard"):
        assert _signed_in(role).post(START, json={}).status_code == 403
    assert api["calls"] == [] and api["audit"] == []

    response = _signed_in("operator.approver").post(START, json={"maxOpenTasks": 4})
    assert response.status_code == 201 and response.json()["run"]["runId"] == "exp_1"
    method, path, body, _ = api["calls"][0]
    assert (method, path) == ("POST", "/start")
    assert body["startedBy"] == "op_exp" and body["maxOpenTasks"] == 4 and body["workspaceId"] is None
    assert api["audit"][0]["action"] == "consensus.experiment.start" and api["audit"][0]["email"] == "exp_1"


def test_start_rejects_an_invalid_concurrency(api: dict[str, Any]) -> None:
    client = _signed_in("operator.approver")
    assert client.post(START, json={"maxOpenTasks": 0}).status_code == 422
    assert client.post(START, json={"maxOpenTasks": 500}).status_code == 422
    assert api["calls"] == []


def test_stop_needs_write_permission_and_is_audited(api: dict[str, Any]) -> None:
    assert _signed_in("operator.readonly").post(STOP).status_code == 403
    assert api["calls"] == []
    response = _signed_in("operator.standard").post(STOP)
    assert response.status_code == 200
    assert api["calls"][0][:2] == ("POST", "/stop")
    assert api["audit"][0]["action"] == "consensus.experiment.stop"


def test_status_report_and_runs_are_read_only(api: dict[str, Any]) -> None:
    client = _signed_in("operator.readonly")
    assert client.get("/internal/operations/consensus-experiment/status", params={"runId": "exp_1"}).status_code == 200
    assert client.get("/internal/operations/consensus-experiment/report").status_code == 200
    assert client.get("/internal/operations/consensus-experiment/runs").status_code == 200
    assert [call[:2] for call in api["calls"]] == [("GET", "/status"), ("GET", "/report"), ("GET", "/runs")]
    assert api["calls"][0][3] == {"runId": "exp_1"} and api["audit"] == []
    assert TestClient(app).get("/internal/operations/consensus-experiment/status").status_code == 401


def test_a_runner_error_keeps_its_code_and_status(api: dict[str, Any]) -> None:
    api["raise"] = OperationsServiceError(
        code="EXPERIMENT_ALREADY_RUNNING", status=409, title="Consensus experiment request rejected", detail="exp_9"
    )
    response = _signed_in("operator.approver").post(START, json={})
    assert response.status_code == 409
    assert response.json()["code"] == "EXPERIMENT_ALREADY_RUNNING"
    assert api["audit"] == []  # a refused start is not recorded as a start


def test_experiment_is_refused_outside_development(api: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    client = _signed_in("operator.approver")
    monkeypatch.setattr(operations_module, "dev_login_enabled", lambda _settings: False)
    assert client.post(START, json={}).status_code == 501
    assert client.get("/internal/operations/consensus-experiment/status").status_code == 501
    assert api["calls"] == []


# The proxy keeps the runner's error code and status


class _Transport(httpx.AsyncBaseTransport):
    def __init__(self, handler: Any) -> None:
        self._handler = handler

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return self._handler(request)


def _patch_client(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    real = httpx.AsyncClient

    def factory(**kwargs: Any) -> httpx.AsyncClient:
        kwargs.pop("trust_env", None)
        return real(transport=_Transport(handler), **kwargs)

    monkeypatch.setattr(proxy.httpx, "AsyncClient", factory)


@pytest.mark.anyio
async def test_proxy_maps_a_runner_rejection(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/internal/dev/consensus-experiment/start"
        return httpx.Response(409, json={"detail": {"code": "EXPERIMENT_ALREADY_RUNNING", "detail": "exp_9"}})

    _patch_client(monkeypatch, handler)
    with pytest.raises(OperationsServiceError) as caught:
        await proxy.call_experiment("POST", "/start", json={})
    assert (caught.value.code, caught.value.status, caught.value.detail) == ("EXPERIMENT_ALREADY_RUNNING", 409, "exp_9")


@pytest.mark.anyio
async def test_proxy_reports_an_unreachable_api_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    _patch_client(monkeypatch, handler)
    with pytest.raises(OperationsServiceError) as caught:
        await proxy.call_experiment("GET", "/status")
    assert (caught.value.code, caught.value.status) == ("UPSTREAM_UNAVAILABLE", 503)


@pytest.mark.anyio
async def test_proxy_returns_the_json_body_on_success(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_client(monkeypatch, lambda request: httpx.Response(200, json=RUN))
    assert await proxy.call_experiment("GET", "/status") == RUN
