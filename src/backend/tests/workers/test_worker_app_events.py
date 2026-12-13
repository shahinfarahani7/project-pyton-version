from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from edgemint.workers import app_events
from edgemint.workers.app_events import (
    MAX_EVENTS_PER_BATCH,
    MAX_MESSAGE_CHARS,
    MAX_STACK_CHARS,
    RETENTION,
    WorkerAppEventBatch,
    align_client_event_times,
    ingest_worker_app_events,
    purge_expired_worker_app_events,
    redact_text,
    sanitize_attributes,
)
from edgemint.workers.errors import worker_error
from fastapi.testclient import TestClient
from pydantic import ValidationError

DEVICE = UUID("00000000-0000-0000-0000-0000000000d1")


@dataclass
class _Result:
    rowcount: int


class _FakeConnection:
    """Stores worker_app_events rows keyed like the UNIQUE (device, client_event_id) constraint."""

    def __init__(self) -> None:
        self.rows: dict[tuple[UUID, str], dict[str, Any]] = {}
        self.deletes: list[dict[str, Any]] = []

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> _Result:
        sql = str(statement)
        params = params or {}
        if "INSERT INTO public.worker_app_events" in sql:
            key = (params["worker_device_id"], params["client_event_id"])
            if key in self.rows:
                return _Result(0)
            self.rows[key] = dict(params)
            return _Result(1)
        if "DELETE FROM public.worker_app_events" in sql:
            self.deletes.append(dict(params))
            doomed = [k for k, row in self.rows.items() if row["event_at_utc"] < params["cutoff"]]
            for key in doomed[: params["limit"]]:
                del self.rows[key]
            return _Result(len(doomed[: params["limit"]]))
        raise AssertionError(f"unexpected SQL: {sql}")


def _event(event_id: str = "evt-00000001", **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "clientEventId": event_id,
        "sequence": 1,
        "occurredAt": "2026-11-29T08:00:00Z",
        "level": "error",
        "phase": "model",
        "eventCode": "model.download.failed",
        "outcome": "failure",
        "message": "download failed",
        "errorType": "HttpException",
        "errorCode": "MODEL_DOWNLOAD_HTTP",
        "attributes": {"httpStatus": 503, "bytesDone": 1024},
    }
    body.update(overrides)
    return body


@pytest.mark.asyncio
async def test_ingest_stores_metadata_and_deduplicates_resent_events() -> None:
    connection = _FakeConnection()
    batch = WorkerAppEventBatch.model_validate(
        {"appVersion": "5.0.11", "events": [_event("evt-00000001"), _event("evt-00000002", sequence=2)]}
    )
    first = await ingest_worker_app_events(connection, device_id=DEVICE, batch=batch)  # type: ignore[arg-type]
    assert first == {"received": 2, "accepted": 2, "duplicates": 0}

    resent = await ingest_worker_app_events(connection, device_id=DEVICE, batch=batch)  # type: ignore[arg-type]
    assert resent == {"received": 2, "accepted": 0, "duplicates": 2}
    assert len(connection.rows) == 2

    row = connection.rows[(DEVICE, "evt-00000001")]
    assert row["phase"] == "MODEL"
    assert row["app_version"] == "5.0.11"
    assert json.loads(row["attributes_json"]) == {"httpStatus": 503, "bytesDone": 1024}


def test_attributes_outside_allowlist_are_dropped() -> None:
    clean = sanitize_attributes(
        {
            "httpStatus": 500,
            "prompt": "Summarize the confidential contract",
            "output": "model text",
            "accessToken": "abc",
            "email": "user@example.com",
            "nested": {"x": 1},
            "reason": "lease_token=supersecretvalue",
        }
    )
    assert clean == {"httpStatus": 500, "reason": "[redacted]"}


def test_redaction_removes_bearer_tokens_jwts_and_emails() -> None:
    raw = (
        "Authorization: Bearer abcdefghijklmnop "
        "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJlLXZhbHVl "
        "for boss@example.com"
    )
    redacted = redact_text(raw)
    assert "abcdefghijklmnop" not in redacted
    assert "eyJhbGci" not in redacted
    assert "boss@example.com" not in redacted
    assert redacted.count("[redacted]") == 3
    assert redact_text("model.download.failed status=503") == "model.download.failed status=503"


@pytest.mark.asyncio
async def test_long_message_and_stack_are_truncated() -> None:
    connection = _FakeConnection()
    batch = WorkerAppEventBatch.model_validate(
        {"events": [_event(message="m" * 5_000, stackTrace="s" * 40_000)]}
    )
    await ingest_worker_app_events(connection, device_id=DEVICE, batch=batch)  # type: ignore[arg-type]
    row = next(iter(connection.rows.values()))
    assert len(row["message"]) == MAX_MESSAGE_CHARS
    assert len(row["stack_trace"]) == MAX_STACK_CHARS


def test_batch_limit_and_invalid_levels_are_rejected() -> None:
    too_many = [_event(f"evt-{i:08d}", sequence=i) for i in range(MAX_EVENTS_PER_BATCH + 1)]
    with pytest.raises(ValidationError):
        WorkerAppEventBatch.model_validate({"events": too_many})
    with pytest.raises(ValidationError):
        WorkerAppEventBatch.model_validate({"events": []})
    with pytest.raises(ValidationError):
        WorkerAppEventBatch.model_validate({"events": [_event(level="critical")]})
    WorkerAppEventBatch.model_validate(
        {"events": [_event(f"evt-{i:08d}", sequence=i) for i in range(MAX_EVENTS_PER_BATCH)]}
    )


@pytest.mark.asyncio
async def test_purge_deletes_only_rows_older_than_retention() -> None:
    connection = _FakeConnection()
    now = datetime(2026, 11, 29, tzinfo=UTC)
    old = (now - RETENTION - timedelta(minutes=1)).isoformat()
    fresh = (now - RETENTION + timedelta(minutes=1)).isoformat()
    batch = WorkerAppEventBatch.model_validate(
        {"events": [_event("evt-old00001", occurredAt=old), _event("evt-new00001", occurredAt=fresh)]}
    )
    await ingest_worker_app_events(connection, device_id=DEVICE, batch=batch)  # type: ignore[arg-type]
    deleted = await purge_expired_worker_app_events(connection, now=now)  # type: ignore[arg-type]
    assert deleted == 1
    assert list(connection.rows) == [(DEVICE, "evt-new00001")]
    assert connection.deletes[0]["cutoff"] == now - timedelta(days=30)


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    from edgemint.services import worker_registry

    connection = _FakeConnection()
    state: dict[str, Any] = {"connection": connection, "worker": "wrk_owner"}

    @asynccontextmanager
    async def fake_transaction(**_: Any) -> AsyncIterator[_FakeConnection]:
        yield connection

    @dataclass
    class _Session:
        device_id: UUID

    async def fake_resolve(_conn: object, *, access_token: str, expected_worker_public_id: str) -> _Session:
        if access_token != "worker-token":  # noqa: S105
            raise worker_error("AUTH_INVALID_CREDENTIAL")
        if expected_worker_public_id != state["worker"]:
            raise worker_error("TENANT_RESOURCE_NOT_FOUND", detail="worker mismatch")
        return _Session(device_id=DEVICE)

    monkeypatch.setattr(worker_registry, "transaction", fake_transaction)
    monkeypatch.setattr(worker_registry, "resolve_worker_session", fake_resolve)
    state["client"] = TestClient(worker_registry.app)
    yield state


def _post(client: TestClient, worker_id: str, body: dict[str, Any], token: str = "worker-token") -> Any:  # noqa: S107
    return client.post(
        f"/workers/{worker_id}/logs:batch",
        json=body,
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "idem-logs-1"},
    )


def test_logs_batch_route_accepts_events_for_own_worker(registry: dict[str, Any]) -> None:
    response = _post(registry["client"], "wrk_owner", {"appVersion": "5.0.11", "events": [_event()]})
    assert response.status_code == 202
    assert response.json() == {"received": 1, "accepted": 1, "duplicates": 0}
    assert (DEVICE, "evt-00000001") in registry["connection"].rows


def test_logs_batch_route_rejects_other_worker_and_bad_token(registry: dict[str, Any]) -> None:
    other = _post(registry["client"], "wrk_someone_else", {"events": [_event()]})
    assert other.status_code == 404
    bad_token = _post(registry["client"], "wrk_owner", {"events": [_event()]}, token="stolen")  # noqa: S106
    assert bad_token.status_code == 401
    assert registry["connection"].rows == {}


def test_logs_batch_route_rejects_oversized_batch(registry: dict[str, Any]) -> None:
    events = [_event(f"evt-{i:08d}", sequence=i) for i in range(MAX_EVENTS_PER_BATCH + 1)]
    response = _post(registry["client"], "wrk_owner", {"events": events})
    assert response.status_code == 422
    assert registry["connection"].rows == {}


def test_fast_device_clock_is_shifted_onto_server_time() -> None:
    server_now = datetime(2026, 12, 13, 8, 15, tzinfo=UTC)
    started = server_now + timedelta(minutes=12)
    failed = started + timedelta(minutes=8)
    aligned = align_client_event_times([started, failed], server_now=server_now)
    assert aligned[1] == server_now
    assert aligned[0] == server_now - timedelta(minutes=8)


def test_delayed_batch_keeps_the_client_timestamps() -> None:
    server_now = datetime(2026, 12, 13, 8, 15, tzinfo=UTC)
    occurred = server_now - timedelta(minutes=8)
    assert align_client_event_times([occurred], server_now=server_now) == [occurred]


def test_model_funnel_steps_cover_install_to_ready() -> None:
    assert [code for _, code in app_events.MODEL_FUNNEL_STEPS] == [
        "model.download.started",
        "model.download.completed",
        "model.verify.passed",
        "model.activate.succeeded",
        "model.ready",
    ]
