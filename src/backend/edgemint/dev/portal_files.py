"""File library for the customer portal.

The library lists files this server stored for a workspace: task uploads and
result files. It does not invent sample rows.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

# 500 MiB ceiling for the files stored for one workspace.
STORAGE_LIMIT_BYTES = 500 * 1024 * 1024

_files: dict[UUID, dict[str, dict[str, Any]]] = {}


def used_bytes(workspace_id: UUID) -> int:
    return sum(int(row["sizeBytes"]) for row in _files.get(workspace_id, {}).values())


def ensure_capacity(
    workspace_id: UUID,
    *,
    additional_bytes: int,
    replacing_file_id: str | None = None,
) -> None:
    """Reject a store that would take the workspace above the storage ceiling."""
    bucket = _files.get(workspace_id, {})
    used = sum(int(row["sizeBytes"]) for row in bucket.values())
    if replacing_file_id and replacing_file_id in bucket:
        used -= int(bucket[replacing_file_id]["sizeBytes"])
    incoming = additional_bytes if additional_bytes > 0 else 0
    if used + incoming > STORAGE_LIMIT_BYTES:
        raise ValueError("STORAGE_LIMIT_EXCEEDED")


def remember_file(
    workspace_id: UUID,
    *,
    task_id: str,
    role: str,
    name: str,
    size_bytes: int,
    content_type: str,
    created_at: str,
) -> dict[str, Any]:
    file_id = f"fil_{role}_{task_id}"
    ensure_capacity(
        workspace_id,
        additional_bytes=size_bytes,
        replacing_file_id=file_id,
    )
    row = {
        "id": file_id,
        "name": name,
        "status": "ready",
        "sizeBytes": size_bytes,
        "contentType": content_type,
        "role": role,
        "taskId": task_id,
        "createdAt": created_at,
    }
    _files.setdefault(workspace_id, {})[file_id] = row
    return row


def list_files(workspace_id: UUID) -> dict[str, Any]:
    from edgemint.dev import fixtures

    items = list(_files.get(workspace_id, {}).values())
    items.sort(key=lambda item: item.get("createdAt", ""), reverse=True)
    return {
        "items": items,
        "page": fixtures.PAGE,
        "storage": {
            "usedBytes": used_bytes(workspace_id),
            "limitBytes": STORAGE_LIMIT_BYTES,
        },
    }


def delete_file(workspace_id: UUID, file_id: str) -> dict[str, Any] | None:
    bucket = _files.get(workspace_id)
    if bucket is None or file_id not in bucket:
        return None
    row = bucket.pop(file_id)
    task_id = str(row["taskId"])
    from edgemint.dev import fixtures, worker_task_inputs

    if row["role"] == "result":
        worker_task_inputs.release_task_result(task_id)
        fixtures.clear_task_result_artifact(task_id)
    else:
        worker_task_inputs.release_task_input(task_id)
    return row


def forget_workspace(workspace_id: UUID) -> None:
    _files.pop(workspace_id, None)
