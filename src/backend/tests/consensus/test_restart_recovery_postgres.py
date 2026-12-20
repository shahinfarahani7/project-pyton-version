"""PostgreSQL copies of durable inputs and assignment leases (migration 056).

Skipped when ``EDGEMINT_DATABASE_URL`` is not set; a skip here is not a pass.
"""

from __future__ import annotations

import os
from uuid import UUID

import pytest

from edgemint.dev import assignment_leases, durable_inputs

pytestmark = pytest.mark.skipif(not os.environ.get("EDGEMINT_DATABASE_URL"), reason="PostgreSQL not available")

WORKSPACE = UUID("00000000-0000-0000-0000-00000000000c")


def test_sql_input_store_round_trips_and_rejects_a_tampered_hash() -> None:
    durable_inputs.use_store_for_tests(durable_inputs.SqlInputStore())
    try:
        durable_inputs.persist_upload(
            workspace_id=WORKSPACE,
            task_id="tsk_pg_input",
            content=b"persisted-bytes",
            content_type="text/plain",
            file_name="notes.txt",
        )
        recovered = durable_inputs.recover_upload(task_id="tsk_pg_input", workspace_id=WORKSPACE)
        assert recovered is not None and recovered.content == b"persisted-bytes"
        row = durable_inputs.store().get(WORKSPACE, "tsk_pg_input")
        assert row is not None
        durable_inputs.store().put(
            durable_inputs.StoredInput(
                workspace_id=row.workspace_id,
                task_id=row.task_id,
                sha256="0" * 64,
                size_bytes=row.size_bytes,
                content_type=row.content_type,
                file_name=row.file_name,
                content=row.content,
                created_at=row.created_at,
                expires_at=row.expires_at,
            )
        )
        assert durable_inputs.recover_upload(task_id="tsk_pg_input", workspace_id=WORKSPACE) is None
        durable_inputs.forget_upload("tsk_pg_input", WORKSPACE)
        assert durable_inputs.recover_upload(task_id="tsk_pg_input", workspace_id=WORKSPACE) is None
    finally:
        durable_inputs.use_store_for_tests(None)


def test_sql_lease_store_keeps_one_row_per_assignment() -> None:
    assignment_leases.use_store_for_tests(assignment_leases.SqlLeaseStore())
    try:
        first = assignment_leases.record(
            assignment_leases.LeaseRow(
                assignment_id="tsk_pg.A",
                task_id="tsk_pg",
                state="queued",
                slot="A",
                device_public_id="phone_a",
            )
        )
        second = assignment_leases.record(
            assignment_leases.LeaseRow(
                assignment_id="tsk_pg.A",
                task_id="tsk_pg",
                state="running",
                slot="A",
                device_public_id="phone_a",
            )
        )
        assert first.assignment_id == second.assignment_id
        loaded = assignment_leases.lease_for("tsk_pg.A")
        assert loaded is not None and loaded.state == "running"
        assert assignment_leases.task_is_owned("tsk_pg") is True
    finally:
        assignment_leases.use_store_for_tests(None)
