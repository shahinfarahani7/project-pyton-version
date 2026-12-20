"""PostgreSQL side of the consensus test log and the experiment store (migration 055).

Skipped when ``EDGEMINT_DATABASE_URL`` is not set; a skip here is not a pass.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from edgemint.consensus import event_log
from edgemint.dev import consensus_experiment_dataset as dataset_module
from edgemint.dev.consensus_experiment import (
    CaseRow,
    ConsensusExperiment,
    ExperimentError,
    RunRow,
    SqlExperimentStore,
)
from tests.consensus.test_experiment_runner import COST, WORKSPACE, World

pytestmark = pytest.mark.skipif(not os.environ.get("EDGEMINT_DATABASE_URL"), reason="PostgreSQL not available")


@pytest.fixture(autouse=True)
def isolated_log() -> Iterator[None]:
    event_log.set_database_enabled(True)
    event_log.clear_recent_events()
    yield
    event_log.flush(timeout=5)
    event_log.set_database_enabled(None)


def _tag() -> str:
    return f"pg_{secrets.token_hex(5)}"


def _rows(sql: str, **params: object) -> list:
    from edgemint.building_blocks.sync_database import sync_transaction

    with sync_transaction() as connection:
        return list(connection.execute(text(sql), params).mappings().all())


def _execute(sql: str, **params: object) -> None:
    from edgemint.building_blocks.sync_database import sync_transaction

    with sync_transaction() as connection:
        connection.execute(text(sql), params)


# Event table


def test_events_written_through_the_log_match_the_in_memory_view() -> None:
    tag = _tag()
    event_log.log_event(
        "warn",
        "similarity",
        f"{tag}.pair",
        "pair did not agree",
        outcome="failure",
        session_id=f"cns_{tag}",
        task_id=f"tsk_{tag}",
        slot="B",
        error_code="PG_TEST",
        similarityMilli=700,
        response="never stored",
    )
    assert event_log.flush(timeout=10)
    stored = _rows("SELECT * FROM public.consensus_events WHERE event_code = :code", code=f"{tag}.pair")
    assert len(stored) == 1
    row = stored[0]
    memory = next(event for event in event_log.recent_events() if event.event_code == f"{tag}.pair")
    assert (row["level"], row["component"], row["outcome"], row["slot"], row["error_code"]) == (
        memory.level,
        memory.component,
        memory.outcome,
        memory.slot,
        memory.error_code,
    )
    assert (row["session_id"], row["task_id"], row["message"]) == (memory.session_id, memory.task_id, memory.message)
    assert row["attributes_json"] == {"similarityMilli": 700}
    assert row["id"] is not None and row["occurred_at"] is not None


def test_the_database_rejects_bad_levels_slots_and_oversized_attributes() -> None:
    insert = (
        "INSERT INTO public.consensus_events (level, component, event_code, outcome, slot, message, attributes_json) "
        "VALUES (:level, 'engine', 'pg.check', 'none', :slot, 'm', CAST(:attrs AS jsonb))"
    )
    _execute(insert, level="info", slot="A", attrs="{}")  # valid control row
    for params in (
        {"level": "loud", "slot": "A", "attrs": "{}"},
        {"level": "info", "slot": "Z", "attrs": "{}"},
        {"level": "info", "slot": "A", "attrs": '{"x": "' + "y" * 17000 + '"}'},
    ):
        with pytest.raises(DBAPIError):
            _execute(insert, **params)


def test_a_failed_write_leaves_no_partial_rows_and_the_next_batch_still_works(monkeypatch: pytest.MonkeyPatch) -> None:
    tag = _tag()
    real = event_log.insert_events
    calls = {"count": 0}

    def flaky(events: list[event_log.LogEvent]) -> None:
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("connection reset")
        real(events)

    monkeypatch.setattr(event_log, "insert_events", flaky)
    event_log.log_event("error", "engine", f"{tag}.lost", "first write fails")
    assert event_log.flush(timeout=10)
    event_log.log_event("info", "engine", f"{tag}.kept", "second write works")
    assert event_log.flush(timeout=10)
    codes = {row["event_code"] for row in _rows("SELECT event_code FROM public.consensus_events WHERE event_code LIKE :p", p=f"{tag}.%")}
    assert codes == {f"{tag}.kept"}


@pytest.mark.asyncio
async def test_run_filter_finds_events_of_the_runs_tasks_and_retention_purge_keeps_recent_rows() -> None:
    from edgemint.building_blocks.database import transaction
    from edgemint.operations.consensus_logs import (
        ConsensusLogQuery,
        list_consensus_events,
        purge_expired_consensus_events,
        summarize_consensus_events,
    )

    tag = _tag()
    run_id = f"exp_{tag}"
    store = SqlExperimentStore()
    now = datetime.now(tz=UTC)
    run = RunRow(run_id, "running", WORKSPACE, "0" * 64, 1, 1, {}, "admin", False, None, now, now)
    store.create_run(run, [CaseRow(run_id, "C001", 0, "fact_word", "agree")])
    store.update_case(run_id, "C001", status="created", task_id=f"tsk_{tag}", session_id=f"cns_{tag}")
    event_log.log_event("warn", "engine", f"{tag}.by_task", "joined through the case", task_id=f"tsk_{tag}")
    event_log.log_event("info", "engine", f"{tag}.by_run", "carries run id", run_id=run_id)
    event_log.log_event("info", "engine", f"{tag}.other", "different task", task_id="tsk_other")
    assert event_log.flush(timeout=10)

    async with transaction(isolation="READ COMMITTED") as connection:
        body = await list_consensus_events(connection, ConsensusLogQuery(runId=run_id, limit=50))
        summary = await summarize_consensus_events(connection, window=timedelta(hours=1), run_id=run_id)
        removed = await purge_expired_consensus_events(connection, now=now)
    found = {item["eventCode"] for item in body["items"]}
    assert {f"{tag}.by_task", f"{tag}.by_run"} <= found and f"{tag}.other" not in found
    assert any(group["code"] == f"{tag}.by_task" for group in summary["groups"])
    assert removed >= 0
    assert _rows("SELECT 1 FROM public.consensus_events WHERE event_code = :code", code=f"{tag}.by_task")

    async with transaction(isolation="READ COMMITTED") as connection:
        purged = await purge_expired_consensus_events(connection, now=now + timedelta(days=31))
    assert purged >= 3
    assert not _rows("SELECT 1 FROM public.consensus_events WHERE event_code LIKE :p", p=f"{tag}.%")


# Experiment store


def _new_run(store: SqlExperimentStore, cases: int = 3) -> RunRow:
    now = datetime.now(tz=UTC)
    run = RunRow(f"exp_{_tag()}", "running", WORKSPACE, "a" * 64, cases, 2, {"k": 1}, "admin", False, None, now, now)
    store.create_run(run, [CaseRow(run.run_id, f"C{index:03d}", index, "fact_word", "agree") for index in range(cases)])
    return run


@pytest.fixture
def clean_runs() -> Iterator[SqlExperimentStore]:
    _execute("UPDATE public.consensus_experiment_runs SET status = 'interrupted' WHERE status IN ('running','stopping')")
    yield SqlExperimentStore()
    _execute("UPDATE public.consensus_experiment_runs SET status = 'interrupted' WHERE status IN ('running','stopping')")


def test_the_store_round_trips_a_run_and_its_cases(clean_runs: SqlExperimentStore) -> None:
    store = clean_runs
    run = _new_run(store)
    loaded = store.get_run(run.run_id)
    assert loaded is not None and (loaded.status, loaded.total_cases, loaded.config) == ("running", 3, {"k": 1})
    assert loaded.workspace_id == WORKSPACE and loaded.stop_requested is False
    assert store.active_run().run_id == run.run_id
    store.update_case(
        run.run_id,
        "C001",
        status="decided",
        outcome="full_consensus",
        result={"verdict": "correct_agreement", "slots": {"A": {"preview": "Paris"}}},
        decided_at=datetime.now(tz=UTC),
    )
    cases = store.cases(run.run_id)
    assert [case.case_id for case in cases] == ["C000", "C001", "C002"]
    assert cases[1].status == "decided" and cases[1].result["slots"]["A"]["preview"] == "Paris"
    updated = store.update_run(run.run_id, stop_requested=True, status="stopping", reason_code="STOPPED_BY_ADMIN")
    assert (updated.status, updated.stop_requested, updated.reason_code) == ("stopping", True, "STOPPED_BY_ADMIN")


def test_the_database_allows_only_one_active_run(clean_runs: SqlExperimentStore) -> None:
    store = clean_runs
    _new_run(store)
    with pytest.raises(ExperimentError) as caught:
        _new_run(store)
    assert caught.value.code == "EXPERIMENT_ALREADY_RUNNING"
    store.update_run(store.active_run().run_id, status="stopped", finished_at=datetime.now(tz=UTC))
    assert store.active_run() is None
    _new_run(store)  # a finished run no longer blocks a new one


def test_the_database_rejects_an_unknown_status_or_expectation(clean_runs: SqlExperimentStore) -> None:
    run = _new_run(clean_runs)
    with pytest.raises(DBAPIError):
        _execute("UPDATE public.consensus_experiment_runs SET status = 'paused' WHERE run_id = :r", r=run.run_id)
    with pytest.raises(DBAPIError):
        _execute("UPDATE public.consensus_experiment_cases SET expected_consensus = 'maybe' WHERE run_id = :r", r=run.run_id)


def test_a_run_survives_a_restart_and_finishes_on_the_database(clean_runs: SqlExperimentStore) -> None:
    world = World(balance=100 * COST)
    first = ConsensusExperiment(clean_runs, world.dependencies(), poll_seconds=0.01)
    run = first.start(started_by="admin@example.com", workspace_id=WORKSPACE, max_open_tasks=3, begin=False)
    first.tick(run.run_id)
    world.finish("tsk_001", correct=True)

    restarted = ConsensusExperiment(SqlExperimentStore(), world.dependencies(), poll_seconds=0.01)
    assert restarted.status()["run"]["runId"] == run.run_id
    restarted.tick(run.run_id)
    assert restarted.status(run.run_id)["progress"]["decided"] == 1
    assert len(world.created) == 4

    restarted.request_stop()
    world.delivered = set()
    restarted.tick(run.run_id)
    final = SqlExperimentStore().get_run(run.run_id)
    assert (final.status, final.reason_code) == ("stopped", "STOPPED_BY_ADMIN")
    assert final.finished_at is not None
    report = restarted.report(run.run_id)
    assert report["totals"]["status_decided"] == 1 and report["totals"]["status_cancelled"] == 99
    assert dataset_module.dataset_sha256() == report["run"]["datasetSha256"]
