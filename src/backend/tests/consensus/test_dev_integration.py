"""Consensus wiring in the live dev path, and proof that the disabled flag changes nothing."""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from edgemint.building_blocks.settings import Settings
from edgemint.consensus.engine import ConsensusEngine
from edgemint.consensus.errors import ConsensusError
from edgemint.consensus.metrics import ConsensusMetrics
from edgemint.consensus.repository import MemoryConsensusRepository
from edgemint.consensus.selection import WorkerCandidate
from edgemint.consensus.states import SessionState
from edgemint.dev import consensus_bridge, fixtures, worker_assignments
from edgemint.economy.fibonai_token import quote_accepted_task
from edgemint.security import assignment_capability
from edgemint.services import api_gateway
from tests.consensus.harness import OWNERS, PARIS, make_config

pytestmark = pytest.mark.filterwarnings("ignore::jwt.InsecureKeyLengthWarning")
WORKSPACE = fixtures.DEV_WORKSPACE_STAGING
QUESTION = "What is the capital of France?"
ANSWERS = PARIS


def _settings() -> Settings:
    return Settings(_env_file=None, environment="test", jwt_signing_secret="k" * 32)


def _reset_queue() -> None:
    for container in (
        worker_assignments._pending,
        worker_assignments._completed,
    ):
        container.clear()
    for mapping in (
        worker_assignments._delivered_devices,
        worker_assignments._in_flight_devices,
        worker_assignments._failed_devices,
        worker_assignments._delivered_at,
        worker_assignments._reserved_device,
        worker_assignments._pinned_device,
        worker_assignments._assignment_task,
    ):
        mapping.clear()
    worker_assignments._cancelled_ids.clear()
    worker_assignments.clear_online_devices()


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(assignment_capability, "get_settings", _settings)
    monkeypatch.setattr(api_gateway, "settings", _settings())
    _reset_queue()
    fixtures._created_tasks.pop(WORKSPACE, None)
    yield
    _reset_queue()
    fixtures._created_tasks.pop(WORKSPACE, None)
    consensus_bridge.use_engine_for_tests(None)


def _local_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "edgemint.dev.assignment_bridge.dispatch_consensus_for_worker",
        lambda *, session_id: consensus_bridge.dispatch(session_id),
    )
    monkeypatch.setattr(
        "edgemint.dev.assignment_bridge.enqueue_assignment_for_worker",
        lambda *, task_id, task_type: worker_assignments.enqueue_dev_assignment(task_id=task_id, task_type=task_type),
    )


# Safeguard: consensus disabled keeps single-worker dispatch and completion unchanged.


def test_flag_off_task_is_dispatched_to_exactly_one_worker_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    _local_dispatch(monkeypatch)
    assert consensus_bridge.consensus_applies("text.direct") is False
    task = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text=QUESTION)
    assert "consensusSessionId" not in task
    assert task["assignmentId"] == task["id"]
    assert task["fibonaiChargeAtomic"] == quote_accepted_task().charge_atomic
    assert task["fibonaiWorkerRewardAtomic"] == quote_accepted_task().worker_reward_atomic
    pending = worker_assignments.list_pending_assignments()
    assert [item["assignmentId"] for item in pending] == [task["id"]]
    assert urlsplit(pending[0]["outputUploadUrl"]).path == f"/v1/dev/worker/tasks/{task['id']}/output"
    assert "taskPayloadSha256" not in pending[0]

    worker_assignments.note_online_device("phone_1")
    worker_assignments.note_online_device("phone_2")
    monkeypatch.setattr(worker_assignments, "order_idle_phones", lambda ids: sorted(ids))
    first = worker_assignments.claim_next_assignment(device_public_id="phone_1")
    second = worker_assignments.claim_next_assignment(device_public_id="phone_2")
    assert first is not None and first["assignmentId"] == task["id"]
    assert second is None


def test_flag_off_completion_frees_the_phone_for_the_next_task(monkeypatch: pytest.MonkeyPatch) -> None:
    _local_dispatch(monkeypatch)
    first = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text=QUESTION)
    claimed = worker_assignments.claim_next_assignment(device_public_id="phone_1")
    assert claimed is not None and claimed["assignmentId"] == first["id"]
    worker_assignments.mark_completed(first["id"])
    second = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text="Second question?")
    again = worker_assignments.claim_next_assignment(device_public_id="phone_1")
    assert again is not None and again["assignmentId"] == second["id"]


def test_flag_off_upload_settles_the_reservation_like_before(monkeypatch: pytest.MonkeyPatch) -> None:
    _local_dispatch(monkeypatch)
    task = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text=QUESTION)
    claimed = worker_assignments.claim_next_assignment(device_public_id="phone_1")
    url = urlsplit(claimed["outputUploadUrl"])
    credit = AsyncMock(return_value={"balance": 1})
    with patch("edgemint.dev.fibonai_credits.credit_completed_task", credit):
        response = TestClient(api_gateway.app).post(
            f"{url.path}?{url.query}", json={"resultText": ANSWERS[0]}
        )
    assert response.status_code == 201, response.text
    assert credit.await_args.kwargs["device_public_id"] == "phone_1"
    row = fixtures.created_task_row(task["id"])
    assert row["lifecycleStatus"] == "succeeded"
    assert row["fibonaiSettlement"] == "spent"


# Consensus enabled, end to end in one process.


@pytest.fixture
def consensus_on(monkeypatch: pytest.MonkeyPatch) -> ConsensusEngine:
    config = make_config()
    engine = ConsensusEngine(
        MemoryConsensusRepository(),
        config_provider=lambda: config,
        funds=consensus_bridge.FixtureCustomerFunds(),
        metrics=ConsensusMetrics(),
    )
    consensus_bridge.use_engine_for_tests(engine)
    monkeypatch.setattr(consensus_bridge, "current_config", lambda: config)
    monkeypatch.setattr(consensus_bridge, "_require_shared_store", lambda active: None)
    monkeypatch.setattr(
        consensus_bridge,
        "online_candidates",
        lambda: [
            WorkerCandidate(
                device_public_id=device,
                owner_principal_id=OWNERS[index],
                worker_status="active",
                trust_bps=6500,
                last_seen_at=worker_assignments.online_devices_seen().get(device),
                available=True,
                model_ready=True,
            )
            for index, device in enumerate(sorted(worker_assignments.online_devices_seen()))
        ],
    )
    _local_dispatch(monkeypatch)
    return engine


def _online(*devices: str) -> None:
    for device in devices:
        worker_assignments.note_online_device(device)


def _upload(client: TestClient, assignment: dict, text: str):
    url = urlsplit(assignment["outputUploadUrl"])
    return client.post(f"{url.path}?{url.query}", json={"resultText": text, "metrics": {"deviceId": "spoofed"}})


def test_consensus_task_reserves_40_and_dispatches_three_pinned_slots(consensus_on: ConsensusEngine) -> None:
    _online("phone_a", "phone_b", "phone_c", "phone_d")
    task = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text=QUESTION)
    assert task["fibonaiChargeAtomic"] == 400_000
    session = consensus_on.repository.session(task["consensusSessionId"])
    assert session.state == SessionState.COLLECTING_RESPONSES
    pending = worker_assignments.list_pending_assignments()
    assert sorted(item["assignmentId"] for item in pending) == [f"{task['id']}.{slot}" for slot in "ABC"]
    assert len({worker_assignments.pinned_device_for(item["assignmentId"]) for item in pending}) == 3
    for item in pending:
        assert item["taskPayloadSha256"] == session.payload_sha256
        assert "phone_" not in str({k: v for k, v in item.items() if k != "assignmentId"})


def test_consensus_flow_reaches_full_consensus_and_records_only_an_intent(consensus_on: ConsensusEngine) -> None:
    _online("phone_a", "phone_b", "phone_c")
    task = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text=QUESTION)
    client = TestClient(api_gateway.app)
    claimed = {}
    for device in ("phone_a", "phone_b", "phone_c"):
        assignment = worker_assignments.claim_next_assignment(device_public_id=device)
        assert assignment is not None
        claimed[device] = assignment
    assert worker_assignments.claim_next_assignment(device_public_id="phone_late") is None
    credit = AsyncMock()
    with patch("edgemint.dev.fibonai_credits.credit_completed_task", credit):
        for answer, device in zip(ANSWERS, ("phone_a", "phone_b", "phone_c"), strict=True):
            response = _upload(client, claimed[device], answer)
            assert response.status_code == 201, response.text
            assert response.json() == {"assignmentId": claimed[device]["assignmentId"], "status": "received"}
    credit.assert_not_awaited()
    row = fixtures.created_task_row(task["id"])
    assert row["lifecycleStatus"] == "succeeded"
    assert row["resultText"] in ANSWERS
    assert row["consensus"]["outcome"] == "full_consensus"
    assert row["fibonaiSettlement"] == "reserved"
    session = consensus_on.repository.session(task["consensusSessionId"])
    assert session.state == SessionState.SETTLEMENT_PENDING
    plan = consensus_on.repository.plan(session.session_id)
    attempts = consensus_on.repository.settlement_attempts(plan.settlement_id)
    assert [item.status for item in attempts] == ["intent_recorded"]
    assert fixtures.fibonai_reservation(task["id"]).status == "reserved"


def test_consensus_upload_requires_the_slot_token(consensus_on: ConsensusEngine) -> None:
    _online("phone_a", "phone_b", "phone_c")
    task = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text=QUESTION)
    a = worker_assignments.claim_next_assignment(device_public_id="phone_a")
    b = worker_assignments.claim_next_assignment(device_public_id="phone_b")
    client = TestClient(api_gateway.app)
    path_a = urlsplit(a["outputUploadUrl"]).path
    token_b = urlsplit(b["outputUploadUrl"]).query
    assert client.post(path_a, json={"resultText": ANSWERS[0]}).status_code == 401
    assert client.post(f"{path_a}?{token_b}", json={"resultText": ANSWERS[0]}).status_code == 403
    legacy = client.post(f"/v1/dev/worker/tasks/{task['id']}/output", json={"resultText": ANSWERS[0]})
    assert legacy.status_code == 409
    assert consensus_on.repository.responses(task["consensusSessionId"]) == []


def test_no_consensus_fails_the_portal_task_and_holds_funds(consensus_on: ConsensusEngine) -> None:
    _online("phone_a", "phone_b", "phone_c")
    task = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text=QUESTION)
    client = TestClient(api_gateway.app)
    texts = {"phone_a": ANSWERS[0], "phone_b": "Berlin.", "phone_c": "Rome is it."}
    for device, text in texts.items():
        assignment = worker_assignments.claim_next_assignment(device_public_id=device)
        assert _upload(client, assignment, text).status_code == 201
    row = fixtures.created_task_row(task["id"])
    assert row["lifecycleStatus"] == "failed"
    assert row["failureReasonCode"] == "NO_CONSENSUS"
    assert fixtures.fibonai_reservation(task["id"]).status == "reserved"
    assert len(consensus_on.repository.assignments(task["consensusSessionId"])) == 3


def test_too_few_online_workers_waits_without_reducing_the_quorum(consensus_on: ConsensusEngine) -> None:
    _online("phone_a", "phone_b")
    task = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text=QUESTION)
    session = consensus_on.repository.session(task["consensusSessionId"])
    assert session.state == SessionState.AWAITING_ELIGIBLE_WORKERS
    assert worker_assignments.list_pending_assignments() == []
    assert worker_assignments.claim_next_assignment(device_public_id="phone_a") is None


def test_cancelling_a_consensus_task_cancels_every_slot(consensus_on: ConsensusEngine) -> None:
    _online("phone_a", "phone_b", "phone_c")
    task = fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text=QUESTION)
    cancelled = fixtures.cancel_dev_task(WORKSPACE, task["id"])
    assert cancelled["lifecycleStatus"] == "cancelled"
    assert worker_assignments.list_pending_assignments() == []
    for slot in "ABC":
        assert worker_assignments.is_assignment_cancelled(f"{task['id']}.{slot}")
    session = consensus_on.repository.session(task["consensusSessionId"])
    assert session.state == SessionState.REFUND_PENDING
    assert fixtures.fibonai_reservation(task["id"]).status == "reserved"


def test_insufficient_balance_creates_no_session_and_dispatches_nothing(consensus_on: ConsensusEngine) -> None:
    from edgemint.billing.customer_fibon_store import fibon_store

    _online("phone_a", "phone_b", "phone_c")
    available = fixtures.fibonai_available(WORKSPACE)
    filler = quote_accepted_task(task_price_atomic=available, worker_reward_atomic=available)
    fibon_store().reserve(WORKSPACE, "tsk_filler", filler, monthly_allowance=fixtures.monthly_allowance_for(WORKSPACE),
                          now=fixtures._now())
    with pytest.raises(ValueError, match="INSUFFICIENT_FIBONAI"):
        fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text=QUESTION)
    assert worker_assignments.list_pending_assignments() == []
    assert consensus_on.repository.sessions_in_states(frozenset(SessionState)) == []


def test_consensus_without_a_shared_database_is_refused_and_releases_the_reservation(
    consensus_on: ConsensusEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.undo()
    from edgemint.billing import customer_fibon_store

    monkeypatch.setattr(customer_fibon_store, "sync_database_configured", lambda: False)
    monkeypatch.setattr("edgemint.building_blocks.sync_database.sync_database_configured", lambda: False)
    config = make_config()
    monkeypatch.setattr(consensus_bridge, "current_config", lambda: config)
    monkeypatch.setattr(assignment_capability, "get_settings", _settings)
    monkeypatch.setattr(
        "edgemint.building_blocks.settings.get_settings",
        lambda: Settings(_env_file=None, environment="development"),
    )
    consensus_bridge.use_engine_for_tests(None)
    before = fixtures.fibonai_available(WORKSPACE)
    with pytest.raises(ConsensusError, match="CONSENSUS_REQUIRES_DATABASE"):
        fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text=QUESTION)
    assert fixtures.fibonai_available(WORKSPACE) == before
    assert worker_assignments.list_pending_assignments() == []


# Persistent assignment recovery: the in-memory queue is lost on a worker-registry restart.


def _restart_registry() -> None:
    """Lose the in-memory queue and pins while the persisted consensus state survives."""
    _reset_queue()


def _dispatched_task() -> dict:
    _online("phone_a", "phone_b", "phone_c", "phone_d")
    return fixtures.create_dev_task(WORKSPACE, task_type="text.direct", input_text=QUESTION)


def _slot_devices(engine: ConsensusEngine, session_id: str) -> dict[str, str]:
    return {item.assignment_id: item.device_public_id for item in engine.repository.assignments(session_id)}


def test_restart_mid_collection_requeues_the_same_three_slots_for_the_same_devices(
    consensus_on: ConsensusEngine,
) -> None:
    task = _dispatched_task()
    session_id = task["consensusSessionId"]
    pinned_before = _slot_devices(consensus_on, session_id)
    _restart_registry()
    assert worker_assignments.list_pending_assignments() == []
    assert worker_assignments.claim_next_assignment(device_public_id="phone_a") is None

    recovered = consensus_bridge.recover_pinned_assignments()

    assert sorted(recovered) == sorted(pinned_before)
    pending = worker_assignments.list_pending_assignments()
    assert sorted(item["assignmentId"] for item in pending) == sorted(pinned_before)
    assert {item["assignmentId"]: worker_assignments.pinned_device_for(item["assignmentId"]) for item in pending} == (
        pinned_before
    )
    assert all(item["taskPayloadSha256"] == consensus_on.repository.session(session_id).payload_sha256 for item in pending)
    # Persisted state is untouched: still exactly three assignments, no fourth slot.
    assert _slot_devices(consensus_on, session_id) == pinned_before
    # The spare phone gets nothing; each pinned phone gets only its own slot.
    spare = ({"phone_a", "phone_b", "phone_c", "phone_d"} - set(pinned_before.values())).pop()
    assert worker_assignments.claim_next_assignment(device_public_id=spare) is None
    for assignment_id, device in pinned_before.items():
        claimed = worker_assignments.claim_next_assignment(device_public_id=device)
        assert claimed is not None and claimed["assignmentId"] == assignment_id


def test_recovery_is_idempotent_and_never_duplicates_a_queued_slot(consensus_on: ConsensusEngine) -> None:
    task = _dispatched_task()
    # Nothing was lost: the live queue already holds the three slots.
    assert consensus_bridge.recover_pinned_assignments() == []
    assert len(worker_assignments.list_pending_assignments()) == 3
    _restart_registry()
    assert len(consensus_bridge.recover_pinned_assignments()) == 3
    assert consensus_bridge.recover_pinned_assignments() == []
    assert len(worker_assignments.list_pending_assignments()) == 3
    assert len(consensus_on.repository.assignments(task["consensusSessionId"])) == 3


def test_recovery_skips_slots_that_already_have_a_response(consensus_on: ConsensusEngine) -> None:
    task = _dispatched_task()
    session_id = task["consensusSessionId"]
    client = TestClient(api_gateway.app)
    slot_a = next(a for a, d in _slot_devices(consensus_on, session_id).items() if a.endswith(".A"))
    device_a = _slot_devices(consensus_on, session_id)[slot_a]
    claimed = worker_assignments.claim_next_assignment(device_public_id=device_a)
    assert claimed is not None and claimed["assignmentId"] == slot_a
    assert _upload(client, claimed, ANSWERS[0]).status_code == 201

    _restart_registry()
    recovered = consensus_bridge.recover_pinned_assignments()

    assert sorted(recovered) == [f"{task['id']}.B", f"{task['id']}.C"]
    assert slot_a not in {item["assignmentId"] for item in worker_assignments.list_pending_assignments()}
    assert worker_assignments.claim_next_assignment(device_public_id=device_a) is None


def test_recovered_slots_complete_the_consensus_and_a_replayed_upload_is_ignored(
    consensus_on: ConsensusEngine,
) -> None:
    task = _dispatched_task()
    session_id = task["consensusSessionId"]
    pinned = _slot_devices(consensus_on, session_id)
    client = TestClient(api_gateway.app)
    first_slot = f"{task['id']}.A"
    first = worker_assignments.claim_next_assignment(device_public_id=pinned[first_slot])
    assert _upload(client, first, ANSWERS[0]).status_code == 201

    _restart_registry()
    consensus_bridge.recover_pinned_assignments()
    credit = AsyncMock()
    with patch("edgemint.dev.fibonai_credits.credit_completed_task", credit):
        for slot, answer in (("B", ANSWERS[1]), ("C", ANSWERS[2])):
            assignment = worker_assignments.claim_next_assignment(device_public_id=pinned[f"{task['id']}.{slot}"])
            assert assignment is not None
            assert _upload(client, assignment, answer).status_code == 201
        # The phone that answered before the restart is offered nothing and cannot add a response.
        late = _upload(client, first, "A different late answer.")
        assert late.status_code == 201  # acknowledged so the phone stops retrying, never stored again
    credit.assert_not_awaited()
    session = consensus_on.repository.session(session_id)
    assert session.state == SessionState.SETTLEMENT_PENDING
    assert consensus_on.repository.decision(session_id).outcome == "full_consensus"
    stored = {item.assignment_id: item.response_text for item in consensus_on.repository.responses(session_id)}
    assert len(stored) == 3 and stored[first_slot] == ANSWERS[0]
    assert len(consensus_on.repository.assignments(session_id)) == 3


def test_duplicate_upload_of_a_recovered_slot_is_recorded_once(consensus_on: ConsensusEngine) -> None:
    task = _dispatched_task()
    session_id = task["consensusSessionId"]
    pinned = _slot_devices(consensus_on, session_id)
    _restart_registry()
    consensus_bridge.recover_pinned_assignments()
    client = TestClient(api_gateway.app)
    slot_b = f"{task['id']}.B"
    assignment = worker_assignments.claim_next_assignment(device_public_id=pinned[slot_b])
    assert _upload(client, assignment, ANSWERS[1]).status_code == 201
    _upload(client, assignment, "A different answer entirely.")
    stored = [item for item in consensus_on.repository.responses(session_id) if item.assignment_id == slot_b]
    assert len(stored) == 1 and stored[0].response_text == ANSWERS[1]


def test_recovery_skips_slots_past_their_deadline_and_finished_sessions(
    consensus_on: ConsensusEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import timedelta

    task = _dispatched_task()
    session_id = task["consensusSessionId"]
    _restart_registry()
    late = consensus_bridge._now() + timedelta(days=2)
    monkeypatch.setattr(consensus_bridge, "_now", lambda: late)
    assert consensus_bridge.recover_pinned_assignments() == []
    monkeypatch.undo()

    assert fixtures.cancel_dev_task(WORKSPACE, task["id"])["lifecycleStatus"] == "cancelled"
    _restart_registry()
    assert consensus_bridge.recover_pinned_assignments() == []
    assert consensus_on.repository.session(session_id).state == SessionState.REFUND_PENDING


def test_recovery_does_nothing_when_consensus_is_disabled(
    consensus_on: ConsensusEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dispatched_task()
    _restart_registry()
    disabled = make_config(enabled=False)
    monkeypatch.setattr(consensus_bridge, "current_config", lambda: disabled)
    assert consensus_bridge.recover_pinned_assignments() == []
    assert worker_assignments.list_pending_assignments() == []


def test_registry_sweep_runs_the_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from edgemint.services import worker_registry

    calls: list[str] = []
    monkeypatch.setattr(worker_registry, "_dev_worker_assignments_enabled", lambda: True)
    monkeypatch.setattr("edgemint.consensus.config.current_config", lambda: make_config())
    monkeypatch.setattr(consensus_bridge, "dispatch_waiting_sessions", lambda: calls.append("dispatch") or [])
    monkeypatch.setattr(consensus_bridge, "recover_pinned_assignments", lambda: calls.append("recover") or [])
    asyncio.run(worker_registry._dispatch_waiting_consensus_sessions())
    assert calls == ["dispatch", "recover"]
