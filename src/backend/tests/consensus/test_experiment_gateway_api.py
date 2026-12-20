"""api-gateway routes of the experiment, and the log line for a rejected dev worker request."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from edgemint.consensus import event_log
from edgemint.dev import consensus_experiment as experiment_module
from edgemint.dev.consensus_experiment import ConsensusExperiment, MemoryExperimentStore
from edgemint.services import api_gateway
from tests.consensus.test_experiment_runner import COST, WORKSPACE, World

BASE = "/internal/dev/consensus-experiment"


@pytest.fixture
def world() -> Iterator[World]:
    event_log.set_database_enabled(False)
    event_log.clear_recent_events()
    fake = World(balance=100 * COST)
    runner = ConsensusExperiment(MemoryExperimentStore(), fake.dependencies(), poll_seconds=0.01)
    experiment_module.use_experiment_for_tests(runner)
    yield fake
    runner.shutdown()
    experiment_module.use_experiment_for_tests(None)
    event_log.set_database_enabled(None)
    event_log.clear_recent_events()


def test_start_status_stop_and_report_round_trip(world: World) -> None:
    client = TestClient(api_gateway.app)
    idle = client.get(f"{BASE}/status").json()
    assert idle["run"] is None and idle["progress"] is None
    assert client.get(f"{BASE}/report").status_code == 404

    started = client.post(f"{BASE}/start", json={"startedBy": "admin@example.com", "workspaceId": str(WORKSPACE), "maxOpenTasks": 3})
    assert started.status_code == 201, started.text
    run_id = started.json()["run"]["runId"]
    assert started.json()["progress"]["total"] == 100

    status = client.get(f"{BASE}/status", params={"runId": run_id}).json()
    assert status["run"]["runId"] == run_id and status["running"] is True

    stopped = client.post(f"{BASE}/stop")
    assert stopped.status_code == 200 and stopped.json()["run"]["stopRequested"] is True
    report = client.get(f"{BASE}/report", params={"runId": run_id}).json()
    assert len(report["cases"]) == 100
    assert [item["runId"] for item in client.get(f"{BASE}/runs").json()["items"]] == [run_id]


def test_errors_keep_the_code_in_the_body(world: World) -> None:
    client = TestClient(api_gateway.app)
    body = {"startedBy": "admin@example.com", "workspaceId": str(WORKSPACE)}
    assert client.post(f"{BASE}/stop").json()["detail"]["code"] == "EXPERIMENT_NOT_RUNNING"
    assert client.post(f"{BASE}/start", json=body).status_code == 201
    again = client.post(f"{BASE}/start", json=body)
    assert again.status_code == 409 and again.json()["detail"]["code"] == "EXPERIMENT_ALREADY_RUNNING"
    world.consensus_enabled = False
    client.post(f"{BASE}/stop")
    assert client.post(f"{BASE}/start", json={"startedBy": ""}).status_code == 422
    assert client.post(f"{BASE}/start", json={"startedBy": "a", "maxOpenTasks": 0}).status_code == 422


def test_a_rejected_dev_worker_request_is_logged_with_its_status_and_assignment() -> None:
    event_log.set_database_enabled(False)
    event_log.clear_recent_events()
    response = TestClient(api_gateway.app).post(
        "/v1/dev/worker/assignments/tsk_unknown.A/output", json={"resultText": "x"}
    )
    assert response.status_code in {401, 403, 404, 409}
    rejected = [event for event in event_log.recent_events() if event.event_code == "upload.rejected"]
    assert rejected, [event.event_code for event in event_log.recent_events()]
    assert rejected[-1].level == "warn" and rejected[-1].attributes["statusCode"] == response.status_code
    assert rejected[-1].assignment_id == "tsk_unknown.A"
    event_log.clear_recent_events()
