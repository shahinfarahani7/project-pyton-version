"""Durable assignment leases for the in-memory dev worker queue.

worker-registry keeps the live queue in memory. After a restart that memory is empty, so
Stop Experiment and recovery cannot tell a running phone from a task nobody received.
This module records each assignment's state and lease owner. Recovery never inserts a
second row for the same assignment id, and a session still cannot grow past slots A/B/C.
Uncertain rows (missing owner, unknown state) are treated as still owned until the lease
expires.
"""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy import text

from edgemint.consensus.event_log import log_event

STATES = (
    "queued",
    "dispatched",
    "acknowledged",
    "running",
    "completed",
    "expired",
    "cancelled",
    "failed",
)
ACTIVE_STATES = frozenset({"queued", "dispatched", "acknowledged", "running"})
OWNED_STATES = frozenset({"dispatched", "acknowledged", "running"})
TERMINAL_STATES = frozenset({"completed", "expired", "cancelled", "failed"})


def _now() -> datetime:
    return datetime.now(tz=UTC)


def token_digest(token: str | None) -> str | None:
    if not token:
        return None
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class LeaseRow:
    assignment_id: str
    task_id: str
    state: str
    workspace_id: UUID | None = None
    session_id: str | None = None
    slot: str | None = None
    device_public_id: str | None = None
    lease_token_sha256: str | None = None
    fence_token: int = 1
    lease_expires_at: datetime | None = None
    queued_at: datetime | None = None
    dispatched_at: datetime | None = None
    acknowledged_at: datetime | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    cancelled_at: datetime | None = None
    expired_at: datetime | None = None
    failed_at: datetime | None = None
    error_code: str | None = None
    task_type: str | None = None
    payload_sha256: str | None = None
    updated_at: datetime | None = None


class LeaseStore(Protocol):
    def upsert(self, row: LeaseRow) -> LeaseRow: ...

    def get(self, assignment_id: str) -> LeaseRow | None: ...

    def for_task(self, task_id: str) -> list[LeaseRow]: ...

    def active(self) -> list[LeaseRow]: ...

    def delivered_ids(self) -> set[str]: ...


class MemoryLeaseStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._rows: dict[str, LeaseRow] = {}

    def upsert(self, row: LeaseRow) -> LeaseRow:
        with self._lock:
            stored = replace(row, updated_at=_now(), queued_at=row.queued_at or _now())
            self._rows[row.assignment_id] = stored
            return stored

    def get(self, assignment_id: str) -> LeaseRow | None:
        with self._lock:
            return self._rows.get(assignment_id)

    def for_task(self, task_id: str) -> list[LeaseRow]:
        with self._lock:
            return [row for row in self._rows.values() if row.task_id == task_id]

    def active(self) -> list[LeaseRow]:
        with self._lock:
            return [row for row in self._rows.values() if row.state in ACTIVE_STATES]

    def delivered_ids(self) -> set[str]:
        with self._lock:
            ids: set[str] = set()
            for row in self._rows.values():
                if row.state in OWNED_STATES or (row.state in TERMINAL_STATES and row.dispatched_at is not None):
                    ids.add(row.assignment_id)
                    ids.add(row.task_id)
            return ids

    def clear(self) -> None:
        with self._lock:
            self._rows.clear()


_SELECT = """
SELECT assignment_id, task_id, workspace_id, session_id, slot, device_public_id, state,
       lease_token_sha256, fence_token, lease_expires_at, queued_at, dispatched_at,
       acknowledged_at, started_at, completed_at, cancelled_at, expired_at, failed_at,
       error_code, task_type, payload_sha256, updated_at
FROM public.dev_assignment_leases
"""


class SqlLeaseStore:
    def upsert(self, row: LeaseRow) -> LeaseRow:
        from edgemint.building_blocks.sync_database import sync_transaction

        now = _now()
        stored = replace(row, updated_at=now, queued_at=row.queued_at or now)
        with sync_transaction() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO public.dev_assignment_leases (
                      assignment_id, task_id, workspace_id, session_id, slot, device_public_id, state,
                      lease_token_sha256, fence_token, lease_expires_at, queued_at, dispatched_at,
                      acknowledged_at, started_at, completed_at, cancelled_at, expired_at, failed_at,
                      error_code, task_type, payload_sha256, updated_at
                    ) VALUES (
                      :assignment_id, :task_id, :workspace_id, :session_id, :slot, :device_public_id, :state,
                      :lease_token_sha256, :fence_token, :lease_expires_at, :queued_at, :dispatched_at,
                      :acknowledged_at, :started_at, :completed_at, :cancelled_at, :expired_at, :failed_at,
                      :error_code, :task_type, :payload_sha256, :updated_at
                    )
                    ON CONFLICT (assignment_id) DO UPDATE SET
                      task_id = EXCLUDED.task_id,
                      workspace_id = COALESCE(EXCLUDED.workspace_id, public.dev_assignment_leases.workspace_id),
                      session_id = COALESCE(EXCLUDED.session_id, public.dev_assignment_leases.session_id),
                      slot = COALESCE(EXCLUDED.slot, public.dev_assignment_leases.slot),
                      device_public_id = COALESCE(EXCLUDED.device_public_id, public.dev_assignment_leases.device_public_id),
                      state = EXCLUDED.state,
                      lease_token_sha256 = COALESCE(EXCLUDED.lease_token_sha256, public.dev_assignment_leases.lease_token_sha256),
                      fence_token = EXCLUDED.fence_token,
                      lease_expires_at = COALESCE(EXCLUDED.lease_expires_at, public.dev_assignment_leases.lease_expires_at),
                      dispatched_at = COALESCE(EXCLUDED.dispatched_at, public.dev_assignment_leases.dispatched_at),
                      acknowledged_at = COALESCE(EXCLUDED.acknowledged_at, public.dev_assignment_leases.acknowledged_at),
                      started_at = COALESCE(EXCLUDED.started_at, public.dev_assignment_leases.started_at),
                      completed_at = COALESCE(EXCLUDED.completed_at, public.dev_assignment_leases.completed_at),
                      cancelled_at = COALESCE(EXCLUDED.cancelled_at, public.dev_assignment_leases.cancelled_at),
                      expired_at = COALESCE(EXCLUDED.expired_at, public.dev_assignment_leases.expired_at),
                      failed_at = COALESCE(EXCLUDED.failed_at, public.dev_assignment_leases.failed_at),
                      error_code = COALESCE(EXCLUDED.error_code, public.dev_assignment_leases.error_code),
                      task_type = COALESCE(EXCLUDED.task_type, public.dev_assignment_leases.task_type),
                      payload_sha256 = COALESCE(EXCLUDED.payload_sha256, public.dev_assignment_leases.payload_sha256),
                      updated_at = EXCLUDED.updated_at
                    """
                ),
                _params(stored),
            )
        return stored

    def get(self, assignment_id: str) -> LeaseRow | None:
        from edgemint.building_blocks.sync_database import sync_transaction

        with sync_transaction() as connection:
            row = connection.execute(
                text(_SELECT + " WHERE assignment_id = :id"),
                {"id": assignment_id},
            ).mappings().first()
        return None if row is None else _from_mapping(row)

    def for_task(self, task_id: str) -> list[LeaseRow]:
        from edgemint.building_blocks.sync_database import sync_transaction

        with sync_transaction() as connection:
            rows = connection.execute(
                text(_SELECT + " WHERE task_id = :id"),
                {"id": task_id},
            ).mappings().all()
        return [_from_mapping(row) for row in rows]

    def active(self) -> list[LeaseRow]:
        from edgemint.building_blocks.sync_database import sync_transaction

        with sync_transaction() as connection:
            rows = connection.execute(
                text(
                    _SELECT + " WHERE state IN ('queued', 'dispatched', 'acknowledged', 'running')"
                )
            ).mappings().all()
        return [_from_mapping(row) for row in rows]

    def delivered_ids(self) -> set[str]:
        from edgemint.building_blocks.sync_database import sync_transaction

        with sync_transaction() as connection:
            rows = connection.execute(
                text(
                    """
                    SELECT assignment_id, task_id FROM public.dev_assignment_leases
                    WHERE state IN ('dispatched', 'acknowledged', 'running')
                       OR (state IN ('completed', 'expired', 'cancelled', 'failed') AND dispatched_at IS NOT NULL)
                    """
                )
            ).all()
        ids: set[str] = set()
        for row in rows:
            ids.add(str(row.assignment_id))
            ids.add(str(row.task_id))
        return ids


def _params(row: LeaseRow) -> dict[str, Any]:
    return {
        "assignment_id": row.assignment_id,
        "task_id": row.task_id,
        "workspace_id": row.workspace_id,
        "session_id": row.session_id,
        "slot": row.slot,
        "device_public_id": row.device_public_id,
        "state": row.state,
        "lease_token_sha256": row.lease_token_sha256,
        "fence_token": row.fence_token,
        "lease_expires_at": row.lease_expires_at,
        "queued_at": row.queued_at,
        "dispatched_at": row.dispatched_at,
        "acknowledged_at": row.acknowledged_at,
        "started_at": row.started_at,
        "completed_at": row.completed_at,
        "cancelled_at": row.cancelled_at,
        "expired_at": row.expired_at,
        "failed_at": row.failed_at,
        "error_code": row.error_code,
        "task_type": row.task_type,
        "payload_sha256": row.payload_sha256,
        "updated_at": row.updated_at,
    }


def _from_mapping(row: Any) -> LeaseRow:
    return LeaseRow(
        assignment_id=str(row["assignment_id"]),
        task_id=str(row["task_id"]),
        workspace_id=row["workspace_id"],
        session_id=row["session_id"],
        slot=row["slot"],
        device_public_id=row["device_public_id"],
        state=str(row["state"]),
        lease_token_sha256=row["lease_token_sha256"],
        fence_token=int(row["fence_token"]),
        lease_expires_at=row["lease_expires_at"],
        queued_at=row["queued_at"],
        dispatched_at=row["dispatched_at"],
        acknowledged_at=row["acknowledged_at"],
        started_at=row["started_at"],
        completed_at=row["completed_at"],
        cancelled_at=row["cancelled_at"],
        expired_at=row["expired_at"],
        failed_at=row["failed_at"],
        error_code=row["error_code"],
        task_type=row["task_type"],
        payload_sha256=row["payload_sha256"],
        updated_at=row["updated_at"],
    )


_lock = threading.Lock()
_store: LeaseStore | None = None
_memory = MemoryLeaseStore()


def store() -> LeaseStore:
    global _store
    with _lock:
        if _store is None:
            from edgemint.building_blocks.sync_database import sync_database_configured

            _store = SqlLeaseStore() if sync_database_configured() else _memory
        return _store


def use_store_for_tests(replacement: LeaseStore | None) -> None:
    global _store
    with _lock:
        _store = replacement
        if replacement is None:
            _memory.clear()


def record(row: LeaseRow) -> LeaseRow:
    if row.state not in STATES:
        raise ValueError("ASSIGNMENT_STATE_UNKNOWN")
    return store().upsert(row)


def lease_for(assignment_id: str) -> LeaseRow | None:
    return store().get(assignment_id)


def leases_for_task(task_id: str) -> list[LeaseRow]:
    return store().for_task(task_id)


def delivered_assignment_ids() -> set[str]:
    return store().delivered_ids()


def assignment_is_owned(assignment_id: str, *, now: datetime | None = None) -> bool:
    """True when a phone still holds the assignment, or the state is too uncertain to cancel."""
    row = store().get(assignment_id)
    if row is None:
        return False
    if row.state in TERMINAL_STATES:
        return False
    if row.state == "queued":
        return False
    if row.state not in STATES:
        return True
    if row.state in OWNED_STATES:
        if row.device_public_id is None:
            return True
        moment = now or _now()
        if row.lease_expires_at is not None and row.lease_expires_at <= moment:
            return False
        return True
    return True


def task_is_owned(task_id: str, *, now: datetime | None = None) -> bool:
    rows = store().for_task(task_id)
    if any(assignment_is_owned(row.assignment_id, now=now) for row in rows):
        return True
    return assignment_is_owned(task_id, now=now)


def expire_stale(*, now: datetime | None = None) -> list[str]:
    moment = now or _now()
    expired: list[str] = []
    for row in store().active():
        if row.state not in OWNED_STATES:
            continue
        if row.lease_expires_at is None or row.lease_expires_at > moment:
            continue
        record(replace(row, state="expired", expired_at=moment))
        expired.append(row.assignment_id)
        log_event(
            "warn",
            "queue",
            "lease.expired",
            "assignment lease expired without a result",
            outcome="failure",
            task_id=row.task_id,
            assignment_id=row.assignment_id,
            device_public_id=row.device_public_id,
            error_code="ASSIGNMENT_LEASE_EXPIRED",
        )
    return expired
