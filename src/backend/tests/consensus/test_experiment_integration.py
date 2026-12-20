"""The experiment runner on the real portal task path, consensus engine and upload route (single process)."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from edgemint.consensus.engine import ConsensusEngine
from edgemint.consensus.states import SessionState
from edgemint.dev import fixtures, worker_assignments
from edgemint.dev import consensus_experiment_dataset as data
from edgemint.dev.consensus_experiment import ConsensusExperiment, MemoryExperimentStore
from edgemint.services import api_gateway
from tests.consensus.test_dev_integration import (  # noqa: F401 - fixtures used by name
    WORKSPACE,
    _online,
    _upload,
    consensus_on,
    isolated,
)


def _runner() -> ConsensusExperiment:
    return ConsensusExperiment(MemoryExperimentStore(), None, poll_seconds=0.01)  # real dependencies


def _answer_with_three_phones(task_id: str, answers: dict[str, str]) -> None:
    client = TestClient(api_gateway.app)
    credit = AsyncMock()
    with patch("edgemint.dev.fibonai_credits.credit_completed_task", credit):
        for device, text in answers.items():
            assignment = worker_assignments.claim_next_assignment(device_public_id=device)
            assert assignment is not None and assignment["taskId"] == task_id
            assert _upload(client, assignment, text).status_code == 201


def test_one_case_runs_through_the_real_path_and_is_judged_against_its_known_answer(
    consensus_on: ConsensusEngine,  # noqa: F811
) -> None:
    _online("phone_a", "phone_b", "phone_c")
    runner = _runner()
    run = runner.start(started_by="admin@example.com", max_open_tasks=1, begin=False)
    assert run.workspace_id == WORKSPACE
    assert fixtures.fibonai_available(WORKSPACE) >= 100 * 400_000

    runner.tick(run.run_id)
    case = runner.store.cases(run.run_id)[0]
    assert case.status == "created" and case.task_id and case.session_id
    row = fixtures.created_task_row(case.task_id)
    assert row is not None and row["inputText"] == data.dataset()[0].prompt
    assert consensus_on.repository.session(case.session_id).state == SessionState.COLLECTING_RESPONSES

    _answer_with_three_phones(case.task_id, {"phone_a": "Paris", "phone_b": "Paris", "phone_c": "Paris"})
    runner.tick(run.run_id)
    decided = runner.store.cases(run.run_id)[0]
    assert decided.status == "decided" and decided.outcome == "full_consensus"
    assert decided.result["verdict"] == "correct_agreement"
    assert set(decided.result["slots"]) == {"A", "B", "C"}
    assert all(slot["matchesExpected"] is True for slot in decided.result["slots"].values())
    assert decided.result["pairs"]["AB"]["agree"] is True
    assert runner.store.cases(run.run_id)[1].status == "created"  # the next case follows


def test_a_wrong_agreement_on_the_real_path_is_a_false_agreement(
    consensus_on: ConsensusEngine,  # noqa: F811
) -> None:
    _online("phone_a", "phone_b", "phone_c")
    runner = _runner()
    run = runner.start(started_by="admin@example.com", max_open_tasks=1, begin=False)
    runner.tick(run.run_id)
    task_id = runner.store.cases(run.run_id)[0].task_id
    _answer_with_three_phones(task_id, dict.fromkeys(("phone_a", "phone_b", "phone_c"), "Lyon"))
    runner.tick(run.run_id)
    assert runner.store.cases(run.run_id)[0].result["verdict"] == "false_agreement"
    assert runner.report(run.run_id)["rates"]["falseAgreement"] == 1


def test_stop_cancels_the_undelivered_task_and_ends_the_run_on_the_real_path(
    consensus_on: ConsensusEngine,  # noqa: F811
) -> None:
    _online("phone_a", "phone_b", "phone_c")
    runner = _runner()
    run = runner.start(started_by="admin@example.com", max_open_tasks=2, begin=False)
    runner.tick(run.run_id)
    created = [row for row in runner.store.cases(run.run_id) if row.status == "created"]
    assert len(created) == 2

    runner.request_stop()
    runner.tick(run.run_id)

    assert runner.store.get_run(run.run_id).status == "stopped"
    for row in created:
        assert fixtures.created_task_row(row.task_id)["lifecycleStatus"] == "cancelled"
        assert consensus_on.repository.session(row.session_id).state == SessionState.REFUND_PENDING
    assert worker_assignments.list_pending_assignments() == []
    progress = runner.status(run.run_id)["progress"]
    assert progress["pending"] == 0 and progress["decided"] == 0


def test_start_with_no_simulated_workers_grants_nothing_and_creates_no_run(
    consensus_on: ConsensusEngine,  # noqa: F811
) -> None:
    from edgemint.dev.consensus_experiment import ExperimentError

    before = fixtures.fibonai_available(WORKSPACE)
    runner = _runner()
    with pytest.raises(ExperimentError) as caught:
        runner.start(started_by="admin@example.com", max_open_tasks=1, begin=False)
    assert caught.value.code == "NO_ELIGIBLE_WORKERS"
    assert caught.value.detail == "No eligible workers connected"
    assert runner.store.active_run() is None
    assert fixtures.fibonai_available(WORKSPACE) == before
    created = [task for task in fixtures.dev_tasks(WORKSPACE)["items"] if str(task["id"]).startswith("tsk_dev_") and task["id"] != "tsk_dev_staging_draft"]
    assert created == []
    assert worker_assignments.list_pending_assignments() == []


def test_late_and_duplicate_uploads_do_not_change_a_finished_experiment_case(
    consensus_on: ConsensusEngine,  # noqa: F811
) -> None:
    _online("phone_a", "phone_b", "phone_c")
    runner = _runner()
    run = runner.start(started_by="admin@example.com", max_open_tasks=1, begin=False)
    runner.tick(run.run_id)
    case = runner.store.cases(run.run_id)[0]
    client = TestClient(api_gateway.app)
    claimed = []
    credit = AsyncMock()
    with patch("edgemint.dev.fibonai_credits.credit_completed_task", credit):
        for device in ("phone_a", "phone_b", "phone_c"):
            assignment = worker_assignments.claim_next_assignment(device_public_id=device)
            assert assignment is not None
            claimed.append(assignment)
            assert _upload(client, assignment, "Paris").status_code == 201
        runner.tick(run.run_id)
        decided = runner.store.cases(run.run_id)[0]
        assert decided.status == "decided"
        assert _upload(client, claimed[0], "Lyon").status_code == 201
        runner.tick(run.run_id)
    again = runner.store.cases(run.run_id)[0]
    assert again.result["selectedPreview"] == decided.result["selectedPreview"]
    session = consensus_on.repository.session(case.session_id)
    assert len(consensus_on.repository.responses(session.session_id)) == 3
    assert len(consensus_on.repository.assignments(session.session_id)) == 3
    credit.assert_not_awaited()


def test_a_registry_restart_during_the_experiment_does_not_create_a_fourth_slot(
    consensus_on: ConsensusEngine,  # noqa: F811
) -> None:
    from edgemint.dev import consensus_bridge
    from tests.consensus.test_dev_integration import _restart_registry

    _online("phone_a", "phone_b", "phone_c")
    runner = _runner()
    run = runner.start(started_by="admin@example.com", max_open_tasks=1, begin=False)
    runner.tick(run.run_id)
    case = runner.store.cases(run.run_id)[0]
    assert len(consensus_on.repository.assignments(case.session_id)) == 3
    _restart_registry()
    worker_assignments.restore_assignment_leases()
    consensus_bridge.recover_pinned_assignments()
    pending = worker_assignments.list_pending_assignments()
    assert len(pending) == 3
    assert len(consensus_on.repository.assignments(case.session_id)) == 3
    assert {item["assignmentId"][-1] for item in pending} <= {"A", "B", "C"}
