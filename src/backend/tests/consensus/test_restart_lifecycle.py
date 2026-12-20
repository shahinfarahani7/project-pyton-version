"""Assignment leases and durable inputs across a simulated process restart.

These tests use in-memory stores. They never register a real phone.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from edgemint.dev import assignment_leases, durable_inputs, worker_assignments
from tests.consensus.test_dev_integration import _reset_queue  # noqa: F401

WORKSPACE = UUID("00000000-0000-4000-8000-0000000000aa")
OTHER = UUID("00000000-0000-4000-8000-0000000000bb")


def test_a_claimed_assignment_keeps_its_lease_owner_after_the_queue_is_cleared() -> None:
    _reset_queue()
    worker_assignments.enqueue_dev_assignment(task_id="tsk_lease", task_type="text.direct")
    claimed = worker_assignments.claim_next_assignment(device_public_id="phone_a")
    assert claimed is not None
    lease = assignment_leases.lease_for("tsk_lease")
    assert lease is not None
    assert lease.state == "dispatched" and lease.device_public_id == "phone_a"

    _reset_queue()
    assert worker_assignments.list_pending_assignments() == []
    restored = worker_assignments.restore_assignment_leases()
    assert restored["owned"] == 1
    again = worker_assignments.claim_next_assignment(device_public_id="phone_a")
    assert again is not None and again["assignmentId"] == "tsk_lease"
    assert worker_assignments.claim_next_assignment(device_public_id="phone_b") is None


def test_restore_is_idempotent_and_never_duplicates_an_assignment() -> None:
    _reset_queue()
    worker_assignments.enqueue_consensus_assignment(
        assignment_id="tsk_cns.A",
        task_id="tsk_cns",
        task_type="text.direct",
        device_public_id="phone_a",
        payload_sha256="a" * 64,
    )
    _reset_queue()
    first = worker_assignments.restore_assignment_leases()
    second = worker_assignments.restore_assignment_leases()
    assert first["queued"] == 1 and second["skipped"] == 1
    pending = [item["assignmentId"] for item in worker_assignments.list_pending_assignments()]
    assert pending == ["tsk_cns.A"]


def test_started_running_completed_and_cancelled_states_are_distinct() -> None:
    _reset_queue()
    worker_assignments.enqueue_dev_assignment(task_id="tsk_states", task_type="text.direct")
    assert assignment_leases.lease_for("tsk_states").state == "queued"
    worker_assignments.claim_next_assignment(device_public_id="phone_a")
    assert assignment_leases.lease_for("tsk_states").state == "dispatched"
    worker_assignments.mark_started("tsk_states")
    assert assignment_leases.lease_for("tsk_states").state == "running"
    worker_assignments.mark_completed("tsk_states")
    assert assignment_leases.lease_for("tsk_states").state == "completed"

    worker_assignments.enqueue_dev_assignment(task_id="tsk_cancel", task_type="text.direct")
    worker_assignments.claim_next_assignment(device_public_id="phone_a")
    worker_assignments.cancel_dev_assignment("tsk_cancel")
    assert assignment_leases.lease_for("tsk_cancel").state == "cancelled"


def test_an_uncertain_owned_lease_is_not_offered_to_another_phone() -> None:
    assignment_leases.record(
        assignment_leases.LeaseRow(
            assignment_id="tsk_uncertain",
            task_id="tsk_uncertain",
            state="running",
            device_public_id=None,
            lease_expires_at=datetime.now(tz=UTC) + timedelta(hours=1),
        )
    )
    _reset_queue()
    restored = worker_assignments.restore_assignment_leases()
    assert restored["owned"] == 1
    assert worker_assignments.list_pending_assignments() == []
    assert assignment_leases.assignment_is_owned("tsk_uncertain") is True


def test_durable_input_round_trip_checks_hash_and_workspace() -> None:
    payload = b"uploaded-bytes-not-for-logs"
    durable_inputs.persist_upload(
        workspace_id=WORKSPACE,
        task_id="tsk_file",
        content=payload,
        content_type="text/plain",
        file_name="notes.txt",
    )
    recovered = durable_inputs.recover_upload(task_id="tsk_file", workspace_id=WORKSPACE)
    assert recovered is not None and recovered.content == payload
    assert durable_inputs.recover_upload(task_id="tsk_file", workspace_id=OTHER) is None

    row = durable_inputs.store().get(WORKSPACE, "tsk_file")
    assert row is not None
    durable_inputs.store().put(
        durable_inputs.StoredInput(
            workspace_id=WORKSPACE,
            task_id="tsk_file",
            sha256="0" * 64,
            size_bytes=row.size_bytes,
            content_type=row.content_type,
            file_name=row.file_name,
            content=row.content,
            created_at=row.created_at,
            expires_at=row.expires_at,
        )
    )
    assert durable_inputs.recover_upload(task_id="tsk_file", workspace_id=WORKSPACE) is None


def test_expired_inputs_are_purged() -> None:
    durable_inputs.persist_upload(
        workspace_id=WORKSPACE,
        task_id="tsk_old",
        content=b"old",
        content_type="text/plain",
        file_name="old.txt",
    )
    row = durable_inputs.store().get(WORKSPACE, "tsk_old")
    assert row is not None
    durable_inputs.store().put(
        durable_inputs.StoredInput(
            workspace_id=row.workspace_id,
            task_id=row.task_id,
            sha256=row.sha256,
            size_bytes=row.size_bytes,
            content_type=row.content_type,
            file_name=row.file_name,
            content=row.content,
            created_at=row.created_at,
            expires_at=datetime.now(tz=UTC) - timedelta(seconds=1),
        )
    )
    assert durable_inputs.purge_expired_inputs() == 1
    assert durable_inputs.recover_upload(task_id="tsk_old", workspace_id=WORKSPACE) is None
