"""A submitted portal task shows running while a worker is executing it."""

from __future__ import annotations

import asyncio
import importlib
import os
import sys

import pytest
from edgemint.building_blocks.settings import Settings
from edgemint.dev import fixtures, task_events
from edgemint.dev.assignment_bridge import running_task_ids_from_deliveries
from edgemint.services import api_gateway
from fastapi.testclient import TestClient

WORKSPACE = fixtures.DEV_WORKSPACE_PRIMARY
TEST_SIGNING_SECRET = "x" * 32


@pytest.fixture
def gateway_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(
        api_gateway,
        "settings",
        Settings(
            _env_file=None,
            environment="test",
            jwt_signing_secret=TEST_SIGNING_SECRET,
            database_url=os.environ.get("EDGEMINT_DATABASE_URL"),
        ),
    )
    return TestClient(api_gateway.app)


def test_only_in_flight_deliveries_count_as_running() -> None:
    assert running_task_ids_from_deliveries(
        {
            "tsk_run": [{"deviceId": "phone", "state": "running"}],
            "tsk_wait": [{"deviceId": "phone", "state": "delivered"}],
            "tsk_bad": "nope",
        }
    ) == {"tsk_run"}
    assert running_task_ids_from_deliveries(None) == set()


def test_portal_sync_marks_tasks_the_worker_is_executing(monkeypatch: pytest.MonkeyPatch) -> None:
    running = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text="in flight")
    waiting = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text="still queued")

    monkeypatch.setattr(
        "edgemint.dev.assignment_bridge.fetch_running_task_ids_from_worker",
        lambda: {running["id"]},
    )
    fixtures.sync_portal_tasks_running_from_workers()

    running_row = fixtures.dev_task_by_id(running["id"])
    waiting_row = fixtures.dev_task_by_id(waiting["id"])
    assert running_row is not None and running_row["lifecycleStatus"] == "running"
    assert waiting_row is not None and waiting_row["lifecycleStatus"] == "queued"


def test_worker_start_moves_queued_task_to_running() -> None:
    task = fixtures.create_dev_task(
        WORKSPACE,
        task_type="text.direct",
        input_text="hello from the portal",
    )
    assert task["lifecycleStatus"] == "queued"
    assert task["executionStatus"] == "pending"
    assert task["fibonaiSettlement"] == "reserved"

    assert fixtures.mark_dev_task_running(task["id"]) is True

    stored = fixtures.dev_task_by_id(task["id"])
    assert stored is not None
    assert stored["lifecycleStatus"] == "running"
    assert stored["executionStatus"] == "running"
    assert stored["fibonaiSettlement"] == "reserved"
    updated_at = stored["updatedAt"]

    assert fixtures.mark_dev_task_running(task["id"]) is True
    again = fixtures.dev_task_by_id(task["id"])
    assert again is not None
    assert again["lifecycleStatus"] == "running"
    assert again["updatedAt"] == updated_at


def test_running_mark_does_not_reopen_a_finished_task() -> None:
    finished = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text="done")
    assert fixtures.update_dev_task_execution(
        finished["id"],
        lifecycle_status="succeeded",
        execution_status="completed",
        result_preview="answer",
    )
    assert fixtures.mark_dev_task_running(finished["id"]) is True
    stored = fixtures.dev_task_by_id(finished["id"])
    assert stored is not None
    assert stored["lifecycleStatus"] == "succeeded"
    assert stored["executionStatus"] == "completed"

    cancelled = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text="stop")
    assert fixtures.cancel_dev_task(WORKSPACE, cancelled["id"]) is not None
    assert fixtures.mark_dev_task_running(cancelled["id"]) is True
    cancelled_row = fixtures.dev_task_by_id(cancelled["id"])
    assert cancelled_row is not None
    assert cancelled_row["lifecycleStatus"] == "cancelled"

    assert fixtures.mark_dev_task_running("tsk_missing_running") is False


def test_running_mark_publishes_the_portal_task() -> None:
    task = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text="watch me")

    async def collect() -> str:
        queue = await task_events.subscribe(WORKSPACE)
        try:
            assert fixtures.mark_dev_task_running(task["id"]) is True
            payload = await asyncio.wait_for(queue.get(), timeout=1.0)
            while task["id"] not in payload or '"running"' not in payload:
                payload = await asyncio.wait_for(queue.get(), timeout=1.0)
            return payload
        finally:
            await task_events.unsubscribe(WORKSPACE, queue)

    payload = asyncio.run(collect())
    assert "task.updated" in payload
    assert task["id"] in payload


def test_internal_running_route_updates_the_portal_task(gateway_client: TestClient) -> None:
    task = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text="via route")
    response = gateway_client.post(f"/internal/dev/tasks/{task['id']}/running")
    assert response.status_code == 204
    stored = fixtures.dev_task_by_id(task["id"])
    assert stored is not None
    assert stored["lifecycleStatus"] == "running"
    assert stored["executionStatus"] == "running"

    missing = gateway_client.post("/internal/dev/tasks/tsk_missing_running_route/running")
    assert missing.status_code == 404


@pytest.fixture
def development_registry_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("EDGEMINT_ENVIRONMENT", "development")
    monkeypatch.setenv("EDGEMINT_API_GATEWAY_URL", "http://127.0.0.1:9")
    get_settings = importlib.import_module("edgemint.building_blocks.settings").get_settings
    get_settings.cache_clear()
    module_name = "edgemint.services.worker_registry"
    sys.modules.pop(module_name, None)
    worker_registry = importlib.import_module(module_name)
    importlib.reload(worker_registry)
    return TestClient(worker_registry.app)


def test_assignment_started_marks_the_portal_task_running(
    development_registry_client: TestClient,
) -> None:
    task = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text="phone started")
    assert task["lifecycleStatus"] == "queued"

    response = development_registry_client.post(
        f"/assignments/{task['id']}:started",
        headers={
            "Authorization": "Bearer dev-token",
            "Idempotency-Key": "start-portal-running",
        },
    )
    assert response.status_code == 200
    stored = fixtures.dev_task_by_id(task["id"])
    assert stored is not None
    assert stored["lifecycleStatus"] == "running"
    assert stored["executionStatus"] == "running"
