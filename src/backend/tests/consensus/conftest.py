from __future__ import annotations

from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def offline_worker_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer api-gateway's worker-registry lookups from this process instead of HTTP."""
    from edgemint.dev import assignment_bridge, worker_assignments

    monkeypatch.setattr(
        assignment_bridge,
        "fetch_running_task_ids_from_worker",
        lambda: assignment_bridge.running_task_ids_from_deliveries(worker_assignments.delivery_ledger()),
    )
    monkeypatch.setattr(
        assignment_bridge,
        "fetch_pending_assignments_from_worker",
        worker_assignments.list_pending_assignments,
    )
    monkeypatch.setattr(
        assignment_bridge,
        "fetch_open_assignment_task_ids_from_worker",
        lambda: set(worker_assignments.task_ids_with_open_dev_assignments()),
    )
    monkeypatch.setattr(
        assignment_bridge,
        "fetch_open_assignment_task_ids_or_none",
        lambda: set(worker_assignments.task_ids_with_open_dev_assignments()),
    )
    monkeypatch.setattr(
        assignment_bridge,
        "fetch_delivered_assignment_ids_from_worker",
        lambda: {key for key, rows in worker_assignments.delivery_ledger().items() if rows},
    )


@pytest.fixture(autouse=True)
def in_memory_fibon_store(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the dev task flow hermetic when EDGEMINT_DATABASE_URL points at a scratch database.

    The dev FIBON wallet is a separate subsystem with its own funding rules. Only the
    PostgreSQL consensus tests talk to the database; every other consensus test uses
    the in-memory store so its result does not depend on what a shared database holds.
    """
    if request.module.__name__.endswith("test_consensus_postgres"):
        return
    from edgemint.billing import customer_fibon_store

    monkeypatch.setattr(customer_fibon_store, "sync_database_configured", lambda: False)


@pytest.fixture(autouse=True)
def isolated_restart_stores(request: pytest.FixtureRequest) -> Iterator[None]:
    from edgemint.dev import assignment_leases, durable_inputs

    if request.module.__name__.endswith("test_restart_recovery_postgres"):
        yield
        return
    assignment_leases.use_store_for_tests(assignment_leases.MemoryLeaseStore())
    durable_inputs.use_store_for_tests(durable_inputs.MemoryInputStore())
    yield
    assignment_leases.use_store_for_tests(None)
    durable_inputs.use_store_for_tests(None)
