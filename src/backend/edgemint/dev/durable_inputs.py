"""Durable copies of uploaded portal task inputs.

Process memory and the /tmp spool disappear when api-gateway restarts. This module keeps a
copy keyed by workspace and task, with a SHA-256 of the bytes. Recovery verifies the hash
and the workspace before the worker is allowed to see the file. Raw bytes are never logged.
When recovery is impossible the caller must fail the task; this module never substitutes
sample text.
"""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy import text

from edgemint.consensus.event_log import log_event

RETENTION = timedelta(days=7)
MAX_BYTES = 50 * 1024 * 1024


def _now() -> datetime:
    return datetime.now(tz=UTC)


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


@dataclass(frozen=True, slots=True)
class StoredInput:
    workspace_id: UUID
    task_id: str
    sha256: str
    size_bytes: int
    content_type: str
    file_name: str
    content: bytes
    created_at: datetime
    expires_at: datetime


class InputStore(Protocol):
    def put(self, row: StoredInput) -> None: ...

    def get(self, workspace_id: UUID, task_id: str) -> StoredInput | None: ...

    def get_by_task(self, task_id: str) -> StoredInput | None: ...

    def delete(self, workspace_id: UUID, task_id: str) -> None: ...

    def delete_task(self, task_id: str) -> None: ...

    def purge_expired(self, now: datetime | None = None) -> int: ...


class MemoryInputStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._rows: dict[tuple[UUID, str], StoredInput] = {}

    def put(self, row: StoredInput) -> None:
        with self._lock:
            self._rows[(row.workspace_id, row.task_id)] = row

    def get(self, workspace_id: UUID, task_id: str) -> StoredInput | None:
        with self._lock:
            return self._rows.get((workspace_id, task_id))

    def get_by_task(self, task_id: str) -> StoredInput | None:
        with self._lock:
            matches = [row for row in self._rows.values() if row.task_id == task_id]
        if len(matches) != 1:
            return None
        return matches[0]

    def delete(self, workspace_id: UUID, task_id: str) -> None:
        with self._lock:
            self._rows.pop((workspace_id, task_id), None)

    def delete_task(self, task_id: str) -> None:
        with self._lock:
            for key in [key for key in self._rows if key[1] == task_id]:
                del self._rows[key]

    def purge_expired(self, now: datetime | None = None) -> int:
        cutoff = now or _now()
        with self._lock:
            expired = [key for key, row in self._rows.items() if row.expires_at <= cutoff]
            for key in expired:
                del self._rows[key]
        return len(expired)

    def clear(self) -> None:
        with self._lock:
            self._rows.clear()


class SqlInputStore:
    def put(self, row: StoredInput) -> None:
        from edgemint.building_blocks.sync_database import sync_transaction

        with sync_transaction() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO public.dev_task_input_blobs (
                      workspace_id, task_id, sha256, size_bytes, content_type, file_name,
                      content, created_at, expires_at
                    ) VALUES (
                      :workspace_id, :task_id, :sha256, :size_bytes, :content_type, :file_name,
                      :content, :created_at, :expires_at
                    )
                    ON CONFLICT (workspace_id, task_id) DO UPDATE SET
                      sha256 = EXCLUDED.sha256,
                      size_bytes = EXCLUDED.size_bytes,
                      content_type = EXCLUDED.content_type,
                      file_name = EXCLUDED.file_name,
                      content = EXCLUDED.content,
                      created_at = EXCLUDED.created_at,
                      expires_at = EXCLUDED.expires_at
                    """
                ),
                {
                    "workspace_id": row.workspace_id,
                    "task_id": row.task_id,
                    "sha256": row.sha256,
                    "size_bytes": row.size_bytes,
                    "content_type": row.content_type,
                    "file_name": row.file_name,
                    "content": row.content,
                    "created_at": row.created_at,
                    "expires_at": row.expires_at,
                },
            )

    def get(self, workspace_id: UUID, task_id: str) -> StoredInput | None:
        from edgemint.building_blocks.sync_database import sync_transaction

        with sync_transaction() as connection:
            row = connection.execute(
                text(
                    """
                    SELECT workspace_id, task_id, sha256, size_bytes, content_type, file_name,
                           content, created_at, expires_at
                    FROM public.dev_task_input_blobs
                    WHERE workspace_id = :workspace_id AND task_id = :task_id
                    """
                ),
                {"workspace_id": workspace_id, "task_id": task_id},
            ).mappings().first()
        return None if row is None else _from_mapping(row)

    def get_by_task(self, task_id: str) -> StoredInput | None:
        from edgemint.building_blocks.sync_database import sync_transaction

        with sync_transaction() as connection:
            rows = connection.execute(
                text(
                    """
                    SELECT workspace_id, task_id, sha256, size_bytes, content_type, file_name,
                           content, created_at, expires_at
                    FROM public.dev_task_input_blobs
                    WHERE task_id = :task_id
                    """
                ),
                {"task_id": task_id},
            ).mappings().all()
        if len(rows) != 1:
            return None
        return _from_mapping(rows[0])

    def delete(self, workspace_id: UUID, task_id: str) -> None:
        from edgemint.building_blocks.sync_database import sync_transaction

        with sync_transaction() as connection:
            connection.execute(
                text(
                    "DELETE FROM public.dev_task_input_blobs WHERE workspace_id = :workspace_id AND task_id = :task_id"
                ),
                {"workspace_id": workspace_id, "task_id": task_id},
            )

    def delete_task(self, task_id: str) -> None:
        from edgemint.building_blocks.sync_database import sync_transaction

        with sync_transaction() as connection:
            connection.execute(
                text("DELETE FROM public.dev_task_input_blobs WHERE task_id = :task_id"),
                {"task_id": task_id},
            )

    def purge_expired(self, now: datetime | None = None) -> int:
        from edgemint.building_blocks.sync_database import sync_transaction

        cutoff = now or _now()
        with sync_transaction() as connection:
            result = connection.execute(
                text("DELETE FROM public.dev_task_input_blobs WHERE expires_at <= :cutoff"),
                {"cutoff": cutoff},
            )
        return int(result.rowcount or 0)


def _from_mapping(row: Any) -> StoredInput:
    content = bytes(row["content"])
    return StoredInput(
        workspace_id=row["workspace_id"],
        task_id=row["task_id"],
        sha256=str(row["sha256"]),
        size_bytes=int(row["size_bytes"]),
        content_type=str(row["content_type"]),
        file_name=str(row["file_name"]),
        content=content,
        created_at=row["created_at"],
        expires_at=row["expires_at"],
    )


_lock = threading.Lock()
_store: InputStore | None = None
_memory = MemoryInputStore()


def store() -> InputStore:
    global _store
    with _lock:
        if _store is None:
            from edgemint.building_blocks.sync_database import sync_database_configured

            _store = SqlInputStore() if sync_database_configured() else _memory
        return _store


def use_store_for_tests(replacement: InputStore | None) -> None:
    global _store
    with _lock:
        _store = replacement
        if replacement is None:
            _memory.clear()


def persist_upload(
    *,
    workspace_id: UUID,
    task_id: str,
    content: bytes,
    content_type: str,
    file_name: str,
) -> StoredInput:
    if len(content) > MAX_BYTES:
        raise ValueError("INPUT_FILE_TOO_LARGE")
    now = _now()
    row = StoredInput(
        workspace_id=workspace_id,
        task_id=task_id,
        sha256=digest(content),
        size_bytes=len(content),
        content_type=content_type or "application/octet-stream",
        file_name=file_name or "input.bin",
        content=content,
        created_at=now,
        expires_at=now + RETENTION,
    )
    store().put(row)
    log_event(
        "info",
        "queue",
        "input.persisted",
        "uploaded task input stored for restart recovery",
        outcome="success",
        task_id=task_id,
        workspaceId=str(workspace_id),
        sha256=row.sha256,
        sizeBytes=row.size_bytes,
    )
    return row


def recover_upload(*, task_id: str, workspace_id: UUID | None = None) -> StoredInput | None:
    """Return the durable input when the hash and workspace match. Otherwise None."""
    row = store().get(workspace_id, task_id) if workspace_id is not None else store().get_by_task(task_id)
    if row is None:
        return None
    if workspace_id is not None and row.workspace_id != workspace_id:
        log_event(
            "error",
            "queue",
            "input.workspace_mismatch",
            "stored input belongs to a different workspace",
            outcome="failure",
            task_id=task_id,
            error_code="INPUT_WORKSPACE_MISMATCH",
        )
        return None
    if row.expires_at <= _now():
        store().delete(row.workspace_id, row.task_id)
        log_event(
            "warn",
            "queue",
            "input.expired",
            "stored input passed its retention window",
            outcome="failure",
            task_id=task_id,
            error_code="INPUT_EXPIRED",
        )
        return None
    if digest(row.content) != row.sha256 or len(row.content) != row.size_bytes:
        log_event(
            "error",
            "queue",
            "input.integrity_failed",
            "stored input failed its integrity check",
            outcome="failure",
            task_id=task_id,
            error_code="INPUT_INTEGRITY_FAILED",
            sha256=row.sha256,
            sizeBytes=row.size_bytes,
        )
        return None
    log_event(
        "info",
        "recovery",
        "input.recovered",
        "uploaded task input restored after a restart",
        outcome="success",
        task_id=task_id,
        workspaceId=str(row.workspace_id),
        sha256=row.sha256,
        sizeBytes=row.size_bytes,
    )
    return row


def forget_upload(task_id: str, workspace_id: UUID | None = None) -> None:
    if workspace_id is not None:
        store().delete(workspace_id, task_id)
    else:
        store().delete_task(task_id)


def purge_expired_inputs(now: datetime | None = None) -> int:
    removed = store().purge_expired(now)
    if removed:
        log_event(
            "info",
            "queue",
            "input.purged",
            "expired uploaded inputs removed",
            outcome="success",
            removed=removed,
        )
    return removed
