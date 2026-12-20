"""Database-level consensus constraints. Needs PostgreSQL with migrations through 054.

Skipped when ``EDGEMINT_DATABASE_URL`` is not set; a skip here is not a pass.
"""

from __future__ import annotations

import os
import secrets
import threading
from datetime import timedelta

import pytest

requires_postgres = pytest.mark.skipif(
    not os.environ.get("EDGEMINT_DATABASE_URL"), reason="PostgreSQL not available"
)
pytestmark = requires_postgres


@pytest.fixture
def sql_harness():
    from edgemint.consensus.sql_repository import SqlConsensusRepository
    from tests.consensus.harness import make_harness

    def build(**kwargs):
        return make_harness(repository=SqlConsensusRepository(), **kwargs)  # type: ignore[arg-type]

    return build


def _task_id() -> str:
    return f"tsk_pg_{secrets.token_hex(6)}"


def _raw(sql: str, params: dict) -> None:
    from sqlalchemy import text

    from edgemint.building_blocks.sync_database import sync_transaction

    with sync_transaction() as connection:
        connection.execute(text(sql), params)


def test_database_rejects_a_fourth_slot_and_duplicate_owner_or_device(sql_harness) -> None:
    from sqlalchemy.exc import DBAPIError

    from tests.consensus.harness import NOW, OWNERS, dispatched

    harness = sql_harness()
    session, _assignments = dispatched(harness, task_id=_task_id())
    insert = (
        "INSERT INTO public.consensus_assignments (assignment_id, session_id, slot, device_public_id, "
        "owner_principal_id, dispatched_at_utc, deadline_at_utc) VALUES (:a, :s, :slot, :d, :o, :t, :t)"
    )
    cases = [
        {"slot": "D", "d": "dev_new", "o": OWNERS[8]},
        {"slot": "A", "d": "dev_new", "o": OWNERS[8]},
        {"slot": "C", "d": "dev_0", "o": OWNERS[8]},
        {"slot": "C", "d": "dev_new", "o": OWNERS[0]},
    ]
    for case in cases:
        with pytest.raises(DBAPIError):
            _raw(insert, {"a": f"{session.task_id}.X{case['slot']}", "s": session.session_id, "t": NOW, **case})


def test_database_keeps_decisions_and_plans_immutable(sql_harness) -> None:
    from sqlalchemy.exc import DBAPIError

    from tests.consensus.harness import NOW, PARIS, dispatched, respond

    texts = PARIS
    harness = sql_harness()
    session, assignments = dispatched(harness, task_id=_task_id())
    respond(harness, assignments, dict(zip("ABC", texts, strict=True)))
    harness.engine.advance(session.session_id, NOW + timedelta(seconds=20))
    assert harness.repository.decision(session.session_id).outcome == "full_consensus"
    with pytest.raises(DBAPIError, match="CONSENSUS_RECORD_IMMUTABLE"):
        _raw("UPDATE public.consensus_decisions SET outcome = 'no_consensus' WHERE session_id = :s",
             {"s": session.session_id})
    with pytest.raises(DBAPIError, match="CONSENSUS_RECORD_IMMUTABLE"):
        _raw("UPDATE public.consensus_settlement_plans SET held_atomic = 0 WHERE session_id = :s",
             {"s": session.session_id})
    with pytest.raises(DBAPIError, match="CONSENSUS_DECISION_IMMUTABLE"):
        _raw("UPDATE public.consensus_pair_evaluations SET evaluation = '{}'::jsonb WHERE session_id = :s",
             {"s": session.session_id})


def test_database_rejects_a_snapshot_that_breaks_the_invariants(sql_harness) -> None:
    from sqlalchemy.exc import DBAPIError

    from tests.consensus.harness import NOW, open_funded

    harness = sql_harness()
    session = open_funded(harness, task_id=_task_id())
    with pytest.raises(DBAPIError):
        _raw(
            "UPDATE public.consensus_sessions SET config_snapshot = jsonb_set(config_snapshot, '{worker_count}', '5') "
            "WHERE session_id = :s",
            {"s": session.session_id},
        )
    assert NOW


def test_concurrent_finalization_on_postgres_yields_one_decision(sql_harness) -> None:
    from tests.consensus.harness import NOW, PARIS, dispatched, respond

    texts = PARIS
    harness = sql_harness()
    session, assignments = dispatched(harness, task_id=_task_id())
    respond(harness, assignments, dict(zip("ABC", texts, strict=True)))
    barrier = threading.Barrier(4)

    def run() -> None:
        barrier.wait()
        harness.engine.advance(session.session_id, NOW + timedelta(seconds=20))

    threads = [threading.Thread(target=run) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    decided = [
        item for item in harness.repository.transitions(session.session_id)
        if item.to_state in {"consensus_reached", "no_consensus"}
    ]
    assert len(decided) == 1


def test_duplicate_response_is_ignored_by_the_database(sql_harness) -> None:
    from tests.consensus.harness import dispatched, respond

    harness = sql_harness()
    _session, assignments = dispatched(harness, task_id=_task_id())
    assert respond(harness, assignments, {"A": "Paris."}) == {"A": "accepted"}
    assert respond(harness, assignments, {"A": "Lyon."}) == {"A": "duplicate"}


def test_recovery_requeues_only_unanswered_slots_from_postgres(sql_harness, monkeypatch) -> None:
    from edgemint.dev import consensus_bridge, worker_assignments
    from tests.consensus.harness import NOW, dispatched, make_config, respond

    harness = sql_harness()
    session, assignments = dispatched(harness, task_id=_task_id())
    assert respond(harness, assignments, {"A": "Paris."}) == {"A": "accepted"}
    stored = harness.repository.assignments(session.session_id)
    slots = {item.slot: item.assignment_id for item in stored}
    pinned = {item.assignment_id: item.device_public_id for item in stored}
    for assignment_id in slots.values():
        for mapping in (worker_assignments._pinned_device, worker_assignments._assignment_task):
            mapping.pop(assignment_id, None)
    worker_assignments._pending[:] = [
        item for item in worker_assignments._pending if item["assignmentId"] not in slots.values()
    ]
    consensus_bridge.use_engine_for_tests(harness.engine)
    monkeypatch.setattr(consensus_bridge, "current_config", lambda: make_config())
    monkeypatch.setattr(consensus_bridge, "_now", lambda: NOW)
    try:
        recovered = consensus_bridge.recover_pinned_assignments()
        assert {slots["B"], slots["C"]} <= set(recovered)
        assert slots["A"] not in recovered
        for slot in "BC":
            assert worker_assignments.pinned_device_for(slots[slot]) == pinned[slots[slot]]
        assert len(harness.repository.assignments(session.session_id)) == 3
        assert consensus_bridge.recover_pinned_assignments() == []
    finally:
        consensus_bridge.use_engine_for_tests(None)
        for assignment_id in slots.values():
            worker_assignments.mark_completed(assignment_id)
            worker_assignments._pinned_device.pop(assignment_id, None)
            worker_assignments._assignment_task.pop(assignment_id, None)
