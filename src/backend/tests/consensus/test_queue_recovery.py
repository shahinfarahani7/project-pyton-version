"""The worker queue after a restart of worker-registry or api-gateway.

The queue is in the memory of worker-registry. Portal tasks (PostgreSQL in the full stack) are the
source of truth, so a restart must put pending tasks back exactly once and must never run a task on
an input that was lost.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from edgemint.consensus import event_log
from edgemint.dev import assignment_bridge, fixtures, queue_recovery, worker_assignments, worker_task_inputs
from edgemint.services import worker_registry
from tests.consensus.test_dev_integration import (  # noqa: F401 - autouse fixture + helpers
    WORKSPACE,
    _local_dispatch,
    _reset_queue,
    isolated,
)

QUESTION = "What is the capital of France?"


@pytest.fixture(autouse=True)
def local_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Registry calls hit this process's queue; the pin-clearing HTTP call is a no-op."""
    _local_dispatch(monkeypatch)
    monkeypatch.setattr(assignment_bridge, "clear_exclusive_device_pin_on_worker_registry", lambda: None)
    event_log.set_database_enabled(False)
    event_log.clear_recent_events()


def _restart_registry() -> None:
    _reset_queue()


def _restart_gateway() -> None:
    """api-gateway memory is gone: the registered task inputs disappear; the saved task rows stay."""
    worker_task_inputs._TASK_INPUTS.clear()
    worker_task_inputs._INPUT_BLOBS.clear()


def _claim(device: str = "phone_1") -> dict[str, Any] | None:
    return worker_assignments.claim_next_assignment(device_public_id=device)


def _codes() -> list[str]:
    return [event.event_code for event in event_log.recent_events()]


# Pure decision


def _task(**changes: Any) -> dict[str, Any]:
    base = {"id": "tsk_1", "taskType": "text.direct", "lifecycleStatus": "queued", "executionStatus": "pending"}
    return base | changes


@pytest.mark.parametrize(
    ("task", "open_ids", "expected"),
    [
        (_task(), set(), "requeue"),
        (_task(lifecycleStatus="running"), set(), "requeue"),
        (_task(), {"tsk_1"}, "skip"),
        (_task(executionStatus="running"), set(), "skip"),
        (_task(executionStatus="completed", lifecycleStatus="succeeded"), set(), "skip"),
        (_task(lifecycleStatus="cancelled"), set(), "skip"),
        (_task(lifecycleStatus="failed"), set(), "skip"),
        (_task(lifecycleStatus="draft"), set(), "skip"),
        (_task(consensusSessionId="cns_1"), set(), "skip"),
        (_task(id=""), set(), "skip"),
        (_task(inputUploadRequired=True), set(), "input_lost"),
    ],
)
def test_decide_covers_every_state_of_a_portal_task(task: dict[str, Any], open_ids: set[str], expected: str) -> None:
    assert queue_recovery.decide(task, open_ids, has_task_input=lambda _id: False) == expected


def test_an_upload_whose_input_is_still_in_memory_is_requeued_not_failed() -> None:
    task = _task(inputUploadRequired=True)
    assert queue_recovery.decide(task, set(), has_task_input=lambda _id: True) == "requeue"


# Registry restart


def test_a_queued_task_is_put_back_after_the_registry_restarts_and_is_claimable_exactly_once() -> None:
    task = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text=QUESTION)
    assert [item["assignmentId"] for item in worker_assignments.list_pending_assignments()] == [task["id"]]

    _restart_registry()
    assert _claim() is None  # the queue really is empty

    counts = fixtures.sync_all_pending_tasks_to_worker()
    assert counts["requeued"] == 1 and counts["inputLost"] == 0
    claimed = _claim()
    assert claimed is not None and claimed["assignmentId"] == task["id"]
    assert _claim("phone_2") is None

    again = fixtures.sync_all_pending_tasks_to_worker()  # task is claimed now: not queued again
    assert again["requeued"] == 0
    assert _claim("phone_2") is None
    assert "queue.requeued_after_restart" in _codes()


def test_syncing_twice_never_duplicates_a_queued_task() -> None:
    task = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text=QUESTION)
    assert fixtures.sync_all_pending_tasks_to_worker()["requeued"] == 0
    _restart_registry()
    assert fixtures.sync_all_pending_tasks_to_worker()["requeued"] == 1
    assert fixtures.sync_all_pending_tasks_to_worker()["requeued"] == 0
    assert [item["assignmentId"] for item in worker_assignments.list_pending_assignments()] == [task["id"]]


def test_finished_and_cancelled_tasks_are_not_put_back() -> None:
    done = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text=QUESTION)
    cancelled = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text="Second question?")
    waiting = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text="Third question?")
    fixtures.update_dev_task_execution(done["id"], lifecycle_status="succeeded", execution_status="completed", result_text="Paris")
    fixtures.cancel_dev_task(WORKSPACE, cancelled["id"])

    _restart_registry()
    counts = fixtures.sync_all_pending_tasks_to_worker()

    assert counts["requeued"] == 1
    assert [item["assignmentId"] for item in worker_assignments.list_pending_assignments()] == [waiting["id"]]


def test_an_unreachable_registry_queues_nothing_instead_of_guessing(monkeypatch: pytest.MonkeyPatch) -> None:
    fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text=QUESTION)
    _restart_registry()
    monkeypatch.setattr(assignment_bridge, "fetch_open_assignment_task_ids_or_none", lambda: None)
    counts = fixtures.sync_all_pending_tasks_to_worker()
    assert counts["skippedRegistryDown"] >= 1 and counts["requeued"] == 0
    assert worker_assignments.list_pending_assignments() == []


def test_a_finished_task_frees_the_phone_for_the_next_one_after_recovery() -> None:
    """Worker-task-delivery rule: claim, complete, enqueue another, claim again."""
    first = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text=QUESTION)
    claimed = _claim()
    assert claimed is not None and claimed["assignmentId"] == first["id"]
    worker_assignments.mark_completed(first["id"])
    assert first["id"] not in worker_assignments._in_flight_devices

    second = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text="Second question?")
    again = _claim()
    assert again is not None and again["assignmentId"] == second["id"]

    _restart_registry()
    third = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text="Third question?")
    fixtures.sync_all_pending_tasks_to_worker()
    after = _claim()
    assert after is not None and after["assignmentId"] == third["id"]


def test_the_registry_state_carries_a_boot_id_that_changes_per_process() -> None:
    state = worker_assignments.dev_assignment_state()
    assert state["bootId"] == worker_assignments.BOOT_ID and state["bootId"].startswith("boot_")
    assert state["startedAt"]


def test_the_registry_sweep_logs_what_it_rebuilt(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_sync() -> dict[str, int]:
        return {"requeued": 3, "inputLost": 1}

    monkeypatch.setattr(worker_registry, "_dev_worker_assignments_enabled", lambda: True)
    monkeypatch.setattr(worker_registry, "_sync_portal_tasks_to_worker_queue", fake_sync, raising=False)
    asyncio.run(worker_registry._rebuild_dev_queue("startup"))
    codes = _codes()
    assert "registry.started" in codes
    rebuilt = next(event for event in event_log.recent_events() if event.event_code == "queue.rebuilt")
    assert rebuilt.level == "warn"  # a lost input is a warning
    assert rebuilt.attributes["requeued"] == 3 and rebuilt.attributes["inputLost"] == 1
    assert rebuilt.attributes["bootId"] == worker_assignments.BOOT_ID


def test_a_clean_sweep_with_nothing_to_rebuild_stays_quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_sync() -> dict[str, int]:
        return {"requeued": 0, "inputLost": 0}

    monkeypatch.setattr(worker_registry, "_dev_worker_assignments_enabled", lambda: True)
    monkeypatch.setattr(worker_registry, "_sync_portal_tasks_to_worker_queue", fake_sync, raising=False)
    asyncio.run(worker_registry._rebuild_dev_queue("sweep"))
    assert "queue.rebuilt" not in _codes()


# api-gateway restart


def test_summarize_options_survive_an_api_gateway_restart() -> None:
    options = {"keyPointCount": 4, "tone": "neutral"}
    task = fixtures.create_dev_task(
        WORKSPACE,
        task_type="text.summarize",
        input_text="A long document about the history of the bridge. " * 20,
        summarize_options=options,
    )
    before = worker_task_inputs.input_manifest(task["id"])
    assert before["options"]["summarize"] == options
    assert fixtures.created_task_row(task["id"])["summarizeOptions"] == options

    _restart_gateway()
    after = worker_task_inputs.input_manifest(task["id"])
    assert after is not None
    assert after["options"]["summarize"] == options
    assert after["inputText"].startswith("A long document about the history of the bridge.")


def test_an_uploaded_file_lost_in_a_gateway_restart_fails_the_task_instead_of_running_a_sample() -> None:
    task = fixtures.create_dev_task(
        WORKSPACE,
        task_type="text.direct",
        file_name="notes.txt",
        file_mime="text/plain",
        file_bytes=b"The question inside the uploaded file.",
    )
    assert fixtures.created_task_row(task["id"])["inputUploadRequired"] is True
    _restart_gateway()
    from edgemint.dev import durable_inputs

    durable_inputs.forget_upload(task["id"])  # the durable copy is gone too: recovery is impossible
    _restart_registry()

    assert worker_task_inputs.input_manifest(task["id"]) is None  # never the built-in sample text
    counts = fixtures.sync_all_pending_tasks_to_worker()

    # Reading the task already ran the same recovery (portal reads sync the queue), so the explicit
    # sync has nothing left to do: the failure happens once, never twice.
    assert counts["inputLost"] == 0 and counts["requeued"] == 0
    assert [e.event_code for e in event_log.recent_events()].count("queue.input_lost") == 1
    row = fixtures.created_task_row(task["id"])
    assert row["lifecycleStatus"] == "failed"
    assert row["failureReasonCode"] == queue_recovery.INPUT_LOST_CODE
    assert worker_assignments.list_pending_assignments() == []
    assert fixtures.fibonai_reservation(task["id"]).status != "reserved"  # the reservation was released
    lost = next(event for event in event_log.recent_events() if event.event_code == "queue.input_lost")
    assert (lost.level, lost.task_id, lost.error_code) == ("error", task["id"], queue_recovery.INPUT_LOST_CODE)


def test_an_uploaded_file_survives_an_api_gateway_restart_when_the_durable_copy_is_intact() -> None:
    payload = b"The question inside the uploaded file."
    task = fixtures.create_dev_task(
        WORKSPACE,
        task_type="text.direct",
        file_name="notes.txt",
        file_mime="text/plain",
        file_bytes=payload,
    )
    _restart_gateway()
    manifest = worker_task_inputs.input_manifest(task["id"])
    assert manifest is not None
    assert "The question inside the uploaded file." in str(manifest.get("inputText") or manifest.get("prompt") or "")
    counts = fixtures.sync_all_pending_tasks_to_worker()
    assert counts["inputLost"] == 0
    assert fixtures.created_task_row(task["id"])["lifecycleStatus"] != "failed"
    assert "input.recovered" in _codes()


def test_an_uploaded_file_is_kept_when_only_the_registry_restarted() -> None:
    task = fixtures.create_dev_task(
        WORKSPACE,
        task_type="text.direct",
        file_name="notes.txt",
        file_mime="text/plain",
        file_bytes=b"The question inside the uploaded file.",
    )
    _restart_registry()  # api-gateway still holds the input
    counts = fixtures.sync_all_pending_tasks_to_worker()
    assert counts["requeued"] == 1 and counts["inputLost"] == 0
    claimed = _claim()
    assert claimed is not None and claimed["assignmentId"] == task["id"]
    assert fixtures.created_task_row(task["id"])["lifecycleStatus"] == "queued"
