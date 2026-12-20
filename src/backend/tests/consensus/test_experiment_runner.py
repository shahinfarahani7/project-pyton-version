"""The 100-task experiment runner with a fake portal, FIBON store and consensus store.

Every dependency is injected, so these tests run without phones, HTTP or a database.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from edgemint.consensus import event_log
from edgemint.consensus.records import DecisionRecord, PairRecord, ResponseRecord, SessionRecord
from edgemint.consensus.states import SessionState
from edgemint.dev import consensus_experiment_dataset as data
from edgemint.dev.consensus_experiment import (
    ConsensusExperiment,
    Dependencies,
    ExperimentError,
    MemoryExperimentStore,
    judge_case,
)

WORKSPACE = UUID("00000000-0000-4000-8000-0000000000aa")
COST = 400_000
NOW = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def quiet_log() -> Iterator[None]:
    event_log.set_database_enabled(False)
    event_log.clear_recent_events()
    yield
    event_log.set_database_enabled(None)
    event_log.clear_recent_events()


def _codes() -> list[str]:
    return [event.event_code for event in event_log.recent_events()]


def _session(task_id: str, state: SessionState, reason: str | None = None) -> SessionRecord:
    return SessionRecord(
        session_id=f"cns_{task_id}",
        task_id=task_id,
        workspace_id=str(WORKSPACE),
        task_type="text.direct",
        state=state,
        version=1,
        config_snapshot={},
        config_sha256="0" * 64,
        algorithm_version="v1",
        payload_sha256="1" * 64,
        correlation_id="cor_test",
        is_reference=False,
        reference_task_id=None,
        created_at=NOW,
        updated_at=NOW,
        selection_deadline_at=NOW + timedelta(minutes=5),
        reason_code=reason,
    )


def _response(task_id: str, slot: str, text: str | None, status: str = "valid") -> ResponseRecord:
    return ResponseRecord(
        assignment_id=f"{task_id}.{slot}",
        session_id=f"cns_{task_id}",
        slot=slot,
        status=status,
        response_text=text,
        structured_json=None,
        response_sha256="2" * 64,
        received_at=NOW,
        receipt_sequence=1,
        validation={},
    )


def _decision(task_id: str, outcome: str, selected: str | None) -> DecisionRecord:
    return DecisionRecord(
        session_id=f"cns_{task_id}",
        outcome=outcome,
        ambiguous=False,
        members=("A", "B", "C") if outcome == "full_consensus" else (),
        selected_slot=selected,
        selected_assignment_id=f"{task_id}.{selected}" if selected else None,
        selected_response_sha256=None,
        reason_code="ALL_PAIRS_AGREE" if outcome == "full_consensus" else "NO_COMPATIBLE_PAIR",
        algorithm_version="v1",
        config_sha256="0" * 64,
        model_versions={},
        pair_summary={},
        validation_summary={},
        decided_at=NOW + timedelta(seconds=30),
    )


@dataclass
class World:
    """Fake portal + registry + consensus store."""

    balance: int = 0
    consensus_enabled: bool = True
    environment_ok: bool = True
    billable: bool = True
    delivered: set[str] | None = field(default_factory=set)
    create_error: Exception | None = None
    grant_error: Exception | None = None
    max_grant: int = 100_000 * 10**4
    tasks: dict[str, dict[str, Any]] = field(default_factory=dict)
    views: dict[str, dict[str, Any] | None] = field(default_factory=dict)
    created: list[str] = field(default_factory=list)  # prompts, in creation order
    cancelled: list[str] = field(default_factory=list)
    grants: list[tuple[int, str]] = field(default_factory=list)
    auto: str | None = None  # "correct": decide every new task right away
    eligible: int = 3

    # dependencies

    def create_task(self, _workspace: UUID, prompt: str) -> dict[str, Any]:
        if self.create_error is not None:
            raise self.create_error
        task_id = f"tsk_{len(self.created) + 1:03d}"
        self.created.append(prompt)
        self.balance -= COST
        task = {"id": task_id, "consensusSessionId": f"cns_{task_id}", "lifecycleStatus": "queued"}
        self.tasks[task_id] = task
        self.views[task_id] = self._open_view(task_id)
        if self.auto == "correct":
            self.finish(task_id, correct=True)
        return task

    def cancel_task(self, _workspace: UUID, task_id: str) -> None:
        self.cancelled.append(task_id)
        self.tasks[task_id]["lifecycleStatus"] = "cancelled"
        self.views[task_id] = {
            "session": _session(task_id, SessionState.REFUND_PENDING, "CANCELLED_BY_CUSTOMER"),
            "decision": None,
            "responses": [],
            "pairs": [],
        }

    def grant(self, _workspace: UUID, amount: int, reason: str, _by: str, key: str) -> None:
        if self.grant_error is not None:
            raise self.grant_error
        assert reason and key
        self.balance += amount
        self.grants.append((amount, key))

    def dependencies(self) -> Dependencies:
        return Dependencies(
            create_task=self.create_task,
            task_row=self.tasks.get,
            cancel_task=self.cancel_task,
            delivered_ids=lambda: None if self.delivered is None else set(self.delivered),
            available_atomic=lambda _ws: self.balance,
            task_cost_atomic=lambda: COST,
            grant=self.grant,
            max_grant_atomic=lambda: self.max_grant,
            workspace_billable=lambda _ws: self.billable,
            consensus_enabled=lambda: self.consensus_enabled,
            session_view=lambda task_id: self.views.get(task_id),
            environment_allowed=lambda: self.environment_ok,
            eligible_worker_count=lambda: self.eligible,
        )

    # scenarios

    @staticmethod
    def _open_view(task_id: str) -> dict[str, Any]:
        return {
            "session": _session(task_id, SessionState.COLLECTING_RESPONSES),
            "decision": None,
            "responses": [],
            "pairs": [],
        }

    def finish(self, task_id: str, *, correct: bool, answers: dict[str, str] | None = None) -> None:
        """Decide a task. Questions with a known answer reach consensus on it (or on a wrong one)."""
        ordinal = int(task_id.split("_")[1])
        case = data.dataset()[ordinal - 1]
        if case.expected_consensus == data.EXPECT_DISAGREE:
            texts = answers or {"A": "a poem about the sea", "B": "a line on the moon", "C": "stars and rain"}
            decision = _decision(task_id, "no_consensus", None)
        else:
            right = case.expected_answer
            texts = answers or dict.fromkeys("ABC", right if correct else "Definitely wrong")
            decision = _decision(task_id, "full_consensus", "A")
        self.views[task_id] = {
            "session": _session(task_id, SessionState.CONSENSUS_REACHED),
            "decision": decision,
            "responses": [_response(task_id, slot, text) for slot, text in texts.items()],
            "pairs": [PairRecord(f"cns_{task_id}", "AB", {"status": "agree", "agree": True, "similarityMilli": 900})],
        }
        self.tasks[task_id]["lifecycleStatus"] = "succeeded"

    def fail_capacity(self, task_id: str) -> None:
        self.views[task_id] = {
            "session": _session(task_id, SessionState.FAILED, "CAPACITY_INSUFFICIENT_ELIGIBLE_WORKERS"),
            "decision": None,
            "responses": [],
            "pairs": [],
        }
        self.tasks[task_id]["lifecycleStatus"] = "failed"

    def open_task_ids(self) -> list[str]:
        return [task_id for task_id, view in self.views.items() if view and view["decision"] is None
                and view["session"].state == SessionState.COLLECTING_RESPONSES]


def _runner(world: World, **kwargs: Any) -> ConsensusExperiment:
    return ConsensusExperiment(MemoryExperimentStore(), world.dependencies(), poll_seconds=0.01, **kwargs)


def _start(runner: ConsensusExperiment, **kwargs: Any) -> str:
    run = runner.start(started_by="admin@example.com", workspace_id=WORKSPACE, begin=False, **kwargs)
    return run.run_id


# Start


def test_start_funds_the_shortfall_through_the_grant_path_and_creates_100_pending_cases() -> None:
    world = World(balance=10 * COST)
    runner = _runner(world)
    run_id = _start(runner)
    assert sum(amount for amount, _ in world.grants) == 90 * COST
    assert len({key for _, key in world.grants}) == len(world.grants)
    assert all(key.startswith(f"exp-{run_id}-") for _, key in world.grants)
    status = runner.status(run_id)
    assert status["run"]["status"] == "running" and status["running"] is True
    assert status["progress"]["total"] == 100 and status["progress"]["pending"] == 100
    assert status["run"]["datasetSha256"] == data.dataset_sha256()
    assert status["run"]["config"]["funding"]["grantedAtomic"] == 90 * COST
    assert "runner.funds_granted" in _codes() and "runner.started" in _codes()


def test_start_does_not_grant_when_the_balance_already_covers_the_run() -> None:
    world = World(balance=100 * COST)
    _start(_runner(world))
    assert world.grants == []


def test_funding_is_split_by_the_maximum_grant() -> None:
    world = World(balance=0, max_grant=30 * COST)
    _start(_runner(world))
    assert [amount for amount, _ in world.grants] == [30 * COST, 30 * COST, 30 * COST, 10 * COST]


def test_a_second_start_is_refused_while_one_is_active() -> None:
    world = World(balance=100 * COST)
    runner = _runner(world)
    _start(runner)
    with pytest.raises(ExperimentError) as caught:
        _start(runner)
    assert caught.value.code == "EXPERIMENT_ALREADY_RUNNING"
    assert world.grants == []


@pytest.mark.parametrize(
    ("change", "code", "status"),
    [
        ({"environment_ok": False}, "EXPERIMENT_DEV_ONLY", 403),
        ({"consensus_enabled": False}, "CONSENSUS_DISABLED", 409),
        ({"billable": False}, "EXPERIMENT_WORKSPACE_NOT_BILLABLE", 422),
    ],
)
def test_start_is_refused_and_logged_when_it_cannot_work(change: dict[str, Any], code: str, status: int) -> None:
    world = World(balance=100 * COST, **change)
    runner = _runner(world)
    with pytest.raises(ExperimentError) as caught:
        _start(runner)
    assert (caught.value.code, caught.value.status) == (code, status)
    assert runner.store.active_run() is None and world.created == [] and world.grants == []


def test_start_rejects_an_out_of_range_concurrency() -> None:
    runner = _runner(World(balance=100 * COST))
    for bad in (0, 51):
        with pytest.raises(ExperimentError) as caught:
            _start(runner, max_open_tasks=bad)
        assert caught.value.code == "EXPERIMENT_MAX_OPEN_INVALID"


def test_a_failed_grant_starts_nothing() -> None:
    world = World(balance=0, grant_error=RuntimeError("store unavailable"))
    runner = _runner(world)
    with pytest.raises(ExperimentError) as caught:
        _start(runner)
    assert caught.value.code == "EXPERIMENT_FUNDING_FAILED"
    assert runner.store.active_run() is None and world.created == [] and world.grants == []
    failed = runner.store.latest_run()
    assert failed is not None and failed.status == "failed" and failed.reason_code == "EXPERIMENT_FUNDING_FAILED"
    assert "runner.funding_failed" in _codes()


# Running


def test_tasks_are_created_a_few_at_a_time_never_above_the_limit() -> None:
    world = World(balance=100 * COST)
    runner = _runner(world)
    run_id = _start(runner, max_open_tasks=4)
    runner.tick(run_id)
    assert len(world.created) == 4
    runner.tick(run_id)
    assert len(world.created) == 4  # nothing closed, so nothing new is created
    world.finish("tsk_001", correct=True)
    runner.tick(run_id)
    assert len(world.created) == 5
    assert runner.status(run_id)["progress"]["open"] == 4
    assert world.created[0] == data.dataset()[0].prompt and world.created[4] == data.dataset()[4].prompt


def test_a_full_run_completes_and_every_correct_answer_is_judged_correct() -> None:
    world = World(balance=100 * COST, auto="correct")
    runner = _runner(world)
    run_id = _start(runner, max_open_tasks=10)
    for _ in range(40):
        run = runner.tick(run_id)
        if run is not None and run.status == "completed":
            break
    assert runner.store.get_run(run_id).status == "completed"
    assert len(world.created) == 100
    report = runner.report(run_id)
    assert report["totals"]["status_decided"] == 100
    assert report["rates"]["correctAgreement"] == 90 and report["rates"]["expectedDisagreement"] == 10
    assert report["rates"]["falseAgreement"] == 0 and report["rates"]["falseDisagreement"] == 0
    assert {name: row["cases"] for name, row in report["categories"].items()} == data.CATEGORY_COUNTS
    assert len(report["cases"]) == 100
    assert report["notes"] and "not a semantic accuracy" in report["notes"][0]
    assert "runner.completed" in _codes()


def test_a_wrong_agreement_is_reported_as_a_false_agreement() -> None:
    world = World(balance=100 * COST)
    runner = _runner(world)
    run_id = _start(runner, max_open_tasks=2)
    runner.tick(run_id)
    world.finish("tsk_001", correct=False)
    world.finish("tsk_002", correct=True)
    runner.tick(run_id)
    cases = {item["caseId"]: item for item in runner.report(run_id)["cases"]}
    assert cases["C001"]["verdict"] == "false_agreement"
    assert cases["C002"]["verdict"] == "correct_agreement"
    assert cases["C001"]["taskId"] == "tsk_001" and cases["C001"]["selectedPreview"] == "Definitely wrong"


def test_no_consensus_on_answers_that_were_all_right_is_a_false_disagreement() -> None:
    case = data.dataset()[0]
    result = {
        "outcome": "no_consensus",
        "slots": {slot: {"status": "valid", "matchesExpected": True} for slot in "ABC"},
    }
    assert judge_case(case, result) == "false_disagreement"
    wrong = {
        "outcome": "no_consensus",
        "slots": {"A": {"status": "valid", "matchesExpected": True}, "B": {"status": "valid", "matchesExpected": False}},
    }
    assert judge_case(case, wrong) == "disagreement_with_wrong_answer"
    assert judge_case(case, {"outcome": None}) == "no_result"
    control = next(item for item in data.dataset() if item.expected_consensus == data.EXPECT_DISAGREE)
    assert judge_case(control, {"outcome": "no_consensus"}) == "expected_disagreement"
    assert judge_case(control, {"outcome": "full_consensus"}) == "unexpected_agreement"


def test_a_task_that_vanished_or_has_no_session_fails_its_case_instead_of_hanging() -> None:
    world = World(balance=100 * COST)
    runner = _runner(world)
    run_id = _start(runner, max_open_tasks=2)
    runner.tick(run_id)
    world.views["tsk_001"] = None
    world.tasks["tsk_001"]["lifecycleStatus"] = "failed"
    del world.tasks["tsk_002"]
    world.views["tsk_002"] = None
    runner.tick(run_id)
    by_id = {row.case_id: row for row in runner.store.cases(run_id)}
    assert (by_id["C001"].status, by_id["C001"].outcome) == ("failed", "NO_CONSENSUS_SESSION")
    assert (by_id["C002"].status, by_id["C002"].outcome) == ("failed", "TASK_MISSING")
    assert _codes().count("runner.case_closed") == 2


# Stop


def test_stop_cancels_tasks_no_phone_received_and_lets_delivered_ones_finish() -> None:
    world = World(balance=100 * COST)
    runner = _runner(world)
    run_id = _start(runner, max_open_tasks=4)
    runner.tick(run_id)
    world.delivered = {"tsk_001.A", "tsk_001.B", "tsk_001.C"}
    world.views["tsk_002"]["responses"] = []  # no answer yet, not delivered
    world.views["tsk_003"]["responses"] = [_response("tsk_003", "A", "Paris")]  # a phone already answered

    stopped = runner.request_stop()
    assert stopped.status == "stopping" and stopped.stop_requested
    runner.tick(run_id)

    assert world.cancelled == ["tsk_002", "tsk_004"]
    by_id = {row.case_id: row for row in runner.store.cases(run_id)}
    assert by_id["C002"].status == "cancelled" and by_id["C004"].status == "cancelled"
    assert by_id["C001"].status == "created" and by_id["C003"].status == "created"
    assert runner.store.get_run(run_id).status == "stopping"
    assert len(world.created) == 4  # nothing new after Stop

    world.finish("tsk_001", correct=True)
    world.finish("tsk_003", correct=True)
    runner.tick(run_id)
    final = runner.store.get_run(run_id)
    assert (final.status, final.reason_code) == ("stopped", "STOPPED_BY_ADMIN")
    statuses = runner.status(run_id)["progress"]
    # 2 cancelled before any phone had them, 96 never started
    assert statuses["decided"] == 2 and statuses["cancelled"] == 98 and statuses["pending"] == 0
    never_started = [row for row in runner.store.cases(run_id) if row.outcome == "NOT_STARTED"]
    assert len(never_started) == 96 and world.cancelled == ["tsk_002", "tsk_004"]
    assert runner.store.active_run() is None
    assert {"runner.stop_requested", "runner.case_cancelled"} <= set(_codes())


def test_stop_without_registry_knowledge_cancels_nothing() -> None:
    world = World(balance=100 * COST, delivered=None)
    runner = _runner(world)
    run_id = _start(runner, max_open_tasks=3)
    runner.tick(run_id)
    runner.request_stop()
    runner.tick(run_id)
    assert world.cancelled == []
    assert runner.store.get_run(run_id).status == "stopping"
    assert "runner.stop_delivery_unknown" in _codes()


def test_stop_without_an_active_run_is_a_clear_error() -> None:
    runner = _runner(World())
    with pytest.raises(ExperimentError) as caught:
        runner.request_stop()
    assert (caught.value.code, caught.value.status) == ("EXPERIMENT_NOT_RUNNING", 404)


def test_stop_is_idempotent() -> None:
    world = World(balance=100 * COST)
    runner = _runner(world)
    run_id = _start(runner)
    runner.tick(run_id)
    first = runner.request_stop()
    second = runner.request_stop()
    assert first.run_id == second.run_id and second.status == "stopping"


# Automatic stops


def test_three_capacity_failures_in_a_row_stop_the_run_with_a_reason() -> None:
    world = World(balance=100 * COST)
    runner = _runner(world)
    run_id = _start(runner, max_open_tasks=3)
    runner.tick(run_id)
    for task_id in ("tsk_001", "tsk_002", "tsk_003"):
        world.fail_capacity(task_id)
    runner.tick(run_id)
    runner.tick(run_id)
    run = runner.store.get_run(run_id)
    assert (run.status, run.reason_code) == ("stopped", "NO_ELIGIBLE_WORKERS")
    assert len(world.created) == 3
    assert "runner.auto_stop" in _codes()


def test_running_out_of_funds_stops_instead_of_failing_every_case() -> None:
    world = World(balance=100 * COST)
    runner = _runner(world)
    run_id = _start(runner, max_open_tasks=5)
    world.balance = 2 * COST  # drained by something else after the start
    runner.tick(run_id)
    runner.tick(run_id)
    run = runner.store.get_run(run_id)
    assert run.reason_code == "INSUFFICIENT_FUNDS" and run.status in {"stopping", "stopped"}
    assert len(world.created) == 2
    assert "runner.insufficient_funds" in _codes()


def test_repeated_task_creation_failures_stop_the_run() -> None:
    world = World(balance=100 * COST, create_error=ValueError("INSUFFICIENT_FIBONAI"))
    runner = _runner(world)
    run_id = _start(runner, max_open_tasks=5)
    runner.tick(run_id)
    run = runner.store.get_run(run_id)
    assert run.reason_code == "TASK_CREATE_FAILED"
    failed = [row for row in runner.store.cases(run_id) if row.status == "failed"]
    assert len(failed) == 3 and failed[0].result["failureCode"] == "INSUFFICIENT_FIBONAI"
    runner.tick(run_id)
    assert runner.store.get_run(run_id).status == "stopped"


def test_switching_consensus_off_mid_run_stops_it() -> None:
    world = World(balance=100 * COST)
    runner = _runner(world)
    run_id = _start(runner, max_open_tasks=2)
    runner.tick(run_id)
    world.consensus_enabled = False
    world.finish("tsk_001", correct=True)
    runner.tick(run_id)
    assert runner.store.get_run(run_id).reason_code == "CONSENSUS_DISABLED"


# Restart and background thread


def test_a_restarted_process_continues_the_active_run_from_the_store() -> None:
    world = World(balance=100 * COST)
    first = _runner(world)
    run_id = _start(first, max_open_tasks=3)
    first.tick(run_id)
    world.finish("tsk_001", correct=True)

    restarted = ConsensusExperiment(first.store, world.dependencies(), poll_seconds=0.01)
    assert restarted.status()["running"] is True
    restarted.tick(run_id)
    progress = restarted.status(run_id)["progress"]
    assert progress["decided"] == 1 and progress["open"] == 3
    assert len(world.created) == 4  # no case was created twice


def test_the_background_thread_runs_the_experiment_to_completion() -> None:
    world = World(balance=0, auto="correct")
    runner = ConsensusExperiment(MemoryExperimentStore(), world.dependencies(), poll_seconds=0.01)
    run = runner.start(started_by="admin@example.com", workspace_id=WORKSPACE, max_open_tasks=20)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and runner.store.get_run(run.run_id).status != "completed":
        time.sleep(0.02)
    runner.shutdown()
    assert runner.store.get_run(run.run_id).status == "completed"
    assert runner.report(run.run_id)["rates"]["correctAgreement"] == 90
    # A new run can start once the previous one finished.
    world.balance = 100 * COST
    again = runner.start(started_by="admin@example.com", workspace_id=WORKSPACE, begin=False)
    assert again.run_id != run.run_id
    runner.shutdown()


def test_start_is_refused_when_fewer_than_three_eligible_workers_are_connected() -> None:
    world = World(balance=0, eligible=0)
    runner = _runner(world)
    with pytest.raises(ExperimentError) as caught:
        _start(runner)
    assert caught.value.code == "NO_ELIGIBLE_WORKERS"
    assert caught.value.detail == "No eligible workers connected"
    assert runner.store.active_run() is None
    assert world.created == [] and world.grants == []
    assert runner.status()["eligibleWorkers"] == 0


def test_a_rejected_start_does_not_grant_when_two_workers_are_connected() -> None:
    world = World(balance=0, eligible=2)
    runner = _runner(world)
    with pytest.raises(ExperimentError) as caught:
        _start(runner)
    assert caught.value.code == "NO_ELIGIBLE_WORKERS"
    assert world.grants == [] and runner.store.latest_run() is None


def test_the_run_stops_when_eligible_workers_disconnect() -> None:
    world = World(balance=100 * COST, eligible=3)
    runner = _runner(world)
    run_id = _start(runner, max_open_tasks=2)
    runner.tick(run_id)
    world.eligible = 0
    runner.tick(run_id)
    runner.tick(run_id)
    runner.tick(run_id)
    run = runner.store.get_run(run_id)
    assert run.stop_requested is True and run.reason_code == "NO_ELIGIBLE_WORKERS"


def test_workers_that_reconnect_before_the_disconnect_limit_keep_the_run_going() -> None:
    world = World(balance=100 * COST, eligible=3)
    runner = _runner(world)
    run_id = _start(runner, max_open_tasks=2)
    runner.tick(run_id)
    created = len(world.created)
    world.eligible = 0
    runner.tick(run_id)
    runner.tick(run_id)
    world.eligible = 3
    runner.tick(run_id)
    run = runner.store.get_run(run_id)
    assert run.status == "running" and run.stop_requested is False
    assert len(world.created) >= created


def test_stop_does_not_cancel_a_task_whose_lease_is_still_owned() -> None:
    from edgemint.dev import assignment_leases

    world = World(balance=100 * COST)
    runner = _runner(world)
    run_id = _start(runner, max_open_tasks=1)
    runner.tick(run_id)
    task_id = runner.store.cases(run_id)[0].task_id
    assignment_leases.record(
        assignment_leases.LeaseRow(
            assignment_id=f"{task_id}.A",
            task_id=task_id,
            state="running",
            device_public_id="phone_a",
            slot="A",
        )
    )
    world.delivered = set()  # registry ledger empty after a restart
    runner.request_stop()
    runner.tick(run_id)
    assert task_id not in world.cancelled
    assert runner.store.cases(run_id)[0].status == "created"


def test_the_report_separates_known_answers_from_open_ended_controls_and_marks_missing_metrics() -> None:
    world = World(balance=100 * COST, auto="correct")
    runner = _runner(world)
    run_id = _start(runner)
    for _ in range(120):
        runner.tick(run_id)
        if runner.store.get_run(run_id).status == "completed":
            break
    report = runner.report(run_id)
    assert report["knownAnswer"]["cases"] == 90
    assert report["openEndedControls"]["cases"] == 10
    assert report["metrics"]["semanticAccuracy"]["status"] == "unavailable"
    assert report["metrics"]["duplicateSettlements"]["status"] == "unavailable"
    assert "rate" in report["metrics"]["consensusSuccessRate"]
    assert report["latencyMs"]["p95"] is not None


def test_a_ten_case_pilot_creates_only_ten_cases() -> None:
    world = World(balance=100 * COST)
    runner = _runner(world)
    run = runner.start(
        started_by="admin@example.com", workspace_id=WORKSPACE, max_open_tasks=2, max_cases=10, begin=False
    )
    assert run.total_cases == 10
    assert len(runner.store.cases(run.run_id)) == 10


def test_the_store_allows_one_active_run_and_lists_history() -> None:
    store = MemoryExperimentStore()
    world = World(balance=100 * COST)
    runner = ConsensusExperiment(store, world.dependencies(), poll_seconds=0.01)
    run_id = _start(runner)
    runner.request_stop()
    runner.tick(run_id)
    assert store.active_run() is None
    assert [item["runId"] for item in runner.list_runs()] == [run_id]
