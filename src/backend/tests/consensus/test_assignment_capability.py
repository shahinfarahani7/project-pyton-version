"""Result uploads are bound to the assignment and the server-resolved device."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from edgemint.building_blocks.settings import Settings
from edgemint.dev import dev_worker_api, fixtures, worker_assignments
from edgemint.security import assignment_capability
from edgemint.services import api_gateway

pytestmark = pytest.mark.filterwarnings("ignore::jwt.InsecureKeyLengthWarning")
SECRET = "s" * 32


def _settings(**overrides) -> Settings:
    values = {"_env_file": None, "environment": "test", "jwt_signing_secret": SECRET}
    values.update(overrides)
    return Settings(**values)


@pytest.fixture(autouse=True)
def capability_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(assignment_capability, "get_settings", lambda: _settings())


@pytest.fixture
def fresh_queue() -> None:
    worker_assignments._pending.clear()
    worker_assignments._completed.clear()
    worker_assignments._delivered_devices.clear()
    worker_assignments._in_flight_devices.clear()
    worker_assignments._failed_devices.clear()
    worker_assignments._delivered_at.clear()
    worker_assignments._reserved_device.clear()
    worker_assignments.clear_online_devices()
    yield
    worker_assignments._pending.clear()
    worker_assignments._completed.clear()
    worker_assignments._in_flight_devices.clear()
    worker_assignments._delivered_devices.clear()
    worker_assignments.clear_online_devices()


def test_mint_and_verify_round_trip() -> None:
    token = assignment_capability.mint(
        assignment_id="tsk_1", task_id="tsk_1", device_public_id="dev_a", ttl=timedelta(minutes=5)
    )
    capability = assignment_capability.verify(token, assignment_id="tsk_1")
    assert capability.device_public_id == "dev_a"
    assert capability.task_id == "tsk_1"


def test_tampered_token_is_rejected() -> None:
    token = assignment_capability.mint(
        assignment_id="tsk_1", task_id="tsk_1", device_public_id="dev_a", ttl=timedelta(minutes=5)
    )
    payload, signature = token.split(".")
    forged = assignment_capability._b64(
        assignment_capability._unb64(payload).replace(b"dev_a", b"dev_b")
    )
    with pytest.raises(assignment_capability.CapabilityError, match="ASSIGNMENT_CAPABILITY_INVALID"):
        assignment_capability.verify(f"{forged}.{signature}", assignment_id="tsk_1")


def test_token_for_another_assignment_is_rejected() -> None:
    token = assignment_capability.mint(
        assignment_id="tsk_1.A", task_id="tsk_1", device_public_id="dev_a", ttl=timedelta(minutes=5)
    )
    with pytest.raises(assignment_capability.CapabilityError, match="SCOPE_MISMATCH"):
        assignment_capability.verify(token, assignment_id="tsk_1.B")


def test_expired_token_is_rejected() -> None:
    issued = datetime(2026, 1, 1, tzinfo=UTC)
    token = assignment_capability.mint(
        assignment_id="a", task_id="t", device_public_id="d", ttl=timedelta(seconds=10), now=issued
    )
    with pytest.raises(assignment_capability.CapabilityError, match="EXPIRED"):
        assignment_capability.verify(token, assignment_id="a", now=issued + timedelta(seconds=11))


def test_no_secret_means_no_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        assignment_capability, "get_settings", lambda: _settings(jwt_signing_secret=None)
    )
    assert assignment_capability.capability_available() is False
    with pytest.raises(assignment_capability.CapabilityError, match="SECRET_MISSING"):
        assignment_capability.mint(assignment_id="a", task_id="t", device_public_id="d", ttl=timedelta(1))


def test_claim_binds_the_upload_url_to_the_claiming_device(fresh_queue) -> None:
    worker_assignments.enqueue_dev_assignment(task_id="tsk_bind", task_type="text.classify")
    claimed = worker_assignments.claim_next_assignment(device_public_id="dev_phone_1")
    assert claimed is not None
    url = urlsplit(claimed["outputUploadUrl"])
    assert url.path.endswith("/v1/dev/worker/tasks/tsk_bind/output")
    token = parse_qs(url.query)["assignmentToken"][0]
    capability = assignment_capability.verify(token, assignment_id="tsk_bind")
    assert capability.device_public_id == "dev_phone_1"


def test_claim_without_a_resolved_device_gets_no_token(fresh_queue) -> None:
    worker_assignments.enqueue_dev_assignment(task_id="tsk_anon", task_type="text.classify")
    claimed = worker_assignments.claim_next_assignment(device_public_id=None)
    assert claimed is not None
    assert "assignmentToken" not in claimed["outputUploadUrl"]


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(api_gateway, "settings", _settings())
    return TestClient(api_gateway.app)


def _task(task_type: str = "text.classify") -> dict:
    with patch("edgemint.dev.assignment_bridge.enqueue_assignment_for_worker", return_value={}):
        return fixtures.create_dev_task(
            fixtures.DEV_WORKSPACE_STAGING, task_type=task_type, input_text="I love this product"
        )


def test_reward_goes_to_the_token_device_not_metrics_device_id(gateway: TestClient) -> None:
    task = _task()
    token = assignment_capability.mint(
        assignment_id=task["id"], task_id=task["id"], device_public_id="dev_real", ttl=timedelta(hours=1)
    )
    credit = AsyncMock(return_value={"balance": 1})
    with patch("edgemint.dev.fibonai_credits.credit_completed_task", credit):
        response = gateway.post(
            f"/v1/dev/worker/tasks/{task['id']}/output",
            params={"assignmentToken": token},
            json={"resultText": "positive", "metrics": {"deviceId": "dev_attacker"}},
        )
    assert response.status_code == 201, response.text
    credit.assert_awaited_once()
    assert credit.await_args.kwargs["device_public_id"] == "dev_real"


def test_client_reported_device_id_alone_is_never_paid(gateway: TestClient) -> None:
    task = _task()
    credit = AsyncMock(return_value={"balance": 1})
    with patch("edgemint.dev.fibonai_credits.credit_completed_task", credit):
        response = gateway.post(
            f"/v1/dev/worker/tasks/{task['id']}/output",
            json={"resultText": "positive", "metrics": {"deviceId": "dev_attacker"}},
        )
    assert response.status_code == 201, response.text
    assert response.json()["fibonaiWithheld"] == "ASSIGNMENT_CAPABILITY_REQUIRED"
    credit.assert_not_awaited()
    stored = fixtures.created_task_row(task["id"])
    assert stored is not None and stored["lifecycleStatus"] == "succeeded"


def test_forged_or_foreign_token_is_rejected(gateway: TestClient) -> None:
    task = _task()
    other = assignment_capability.mint(
        assignment_id="tsk_other", task_id="tsk_other", device_public_id="dev_x", ttl=timedelta(hours=1)
    )
    for token in ("garbage", other):
        response = gateway.post(
            f"/v1/dev/worker/tasks/{task['id']}/output",
            params={"assignmentToken": token},
            json={"resultText": "positive"},
        )
        assert response.status_code == 403, response.text
    stored = fixtures.created_task_row(task["id"])
    assert stored is not None and stored["lifecycleStatus"] == "queued"


def test_strict_mode_requires_a_token(gateway: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        dev_worker_api, "get_settings", lambda: _settings(assignment_capability_required=True)
    )
    task = _task()
    response = gateway.post(f"/v1/dev/worker/tasks/{task['id']}/output", json={"resultText": "positive"})
    assert response.status_code == 401
    assert response.json()["detail"] == "ASSIGNMENT_CAPABILITY_REQUIRED"
