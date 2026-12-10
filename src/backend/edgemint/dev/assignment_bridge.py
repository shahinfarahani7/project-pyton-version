from __future__ import annotations

import os
from typing import Any

import httpx

_WORKER_REGISTRY = os.environ.get("EDGEMINT_WORKER_REGISTRY_URL", "http://worker-registry:8080").rstrip("/")


def enqueue_assignment_for_worker(*, task_id: str, task_type: str) -> dict[str, Any]:
    """Push a dev assignment to worker-registry (separate container from api-gateway)."""
    url = f"{_WORKER_REGISTRY}/internal/dev/assignments"
    try:
        with httpx.Client(timeout=5.0) as client:
            response = client.post(url, json={"taskId": task_id, "taskType": task_type})
            response.raise_for_status()
            return response.json()
    except (httpx.HTTPError, OSError, RuntimeError):
        pass

    from edgemint.dev.worker_assignments import enqueue_dev_assignment

    return enqueue_dev_assignment(task_id=task_id, task_type=task_type)


def clear_exclusive_device_pin_on_worker_registry() -> None:
    """Clear dev assignment pin in worker-registry (separate in-memory state from api-gateway)."""
    url = f"{_WORKER_REGISTRY}/internal/dev/clear-exclusive-device-pin"
    try:
        with httpx.Client(timeout=5.0) as client:
            response = client.post(url)
            response.raise_for_status()
    except (httpx.HTTPError, OSError, RuntimeError):
        pass


def fetch_open_assignment_task_ids_from_worker() -> set[str]:
    """Task IDs already handed to a worker (or still queued) on worker-registry."""
    url = f"{_WORKER_REGISTRY}/internal/dev/assignments"
    try:
        with httpx.Client(timeout=5.0) as client:
            response = client.get(url)
            response.raise_for_status()
            body = response.json()
            active = body.get("activeTaskIds")
            if isinstance(active, list):
                return {str(task_id) for task_id in active if task_id}
            items = body.get("items", body)
            if isinstance(items, list):
                return {
                    str(assignment.get("taskId") or assignment.get("assignmentId"))
                    for assignment in items
                    if assignment.get("taskId") or assignment.get("assignmentId")
                }
    except (httpx.HTTPError, OSError, RuntimeError):
        pass

    from edgemint.dev.worker_assignments import task_ids_with_open_dev_assignments

    return set(task_ids_with_open_dev_assignments())


def running_task_ids_from_deliveries(deliveries: Any) -> set[str]:
    """Task ids a worker has claimed and has not finished."""
    if not isinstance(deliveries, dict):
        return set()
    running: set[str] = set()
    for task_id, rows in deliveries.items():
        if not isinstance(rows, list):
            continue
        if any(isinstance(row, dict) and row.get("state") == "running" for row in rows):
            running.add(str(task_id))
    return running


def fetch_running_task_ids_from_worker() -> set[str]:
    """Ask worker-registry which portal tasks a phone is executing.

    Docker injects an HTTP proxy that turns this internal call into a 404,
    so the client ignores that proxy.
    """
    url = f"{_WORKER_REGISTRY}/internal/dev/assignments"
    try:
        with httpx.Client(timeout=1.0, trust_env=False) as client:
            response = client.get(url)
            response.raise_for_status()
            body = response.json()
    except (httpx.HTTPError, OSError, RuntimeError, ValueError):
        from edgemint.dev.worker_assignments import delivery_ledger

        return running_task_ids_from_deliveries(delivery_ledger())
    if not isinstance(body, dict):
        return set()
    return running_task_ids_from_deliveries(body.get("deliveries"))


def fetch_pending_assignments_from_worker() -> list[dict[str, Any]]:
    """Return assignments still queued on worker-registry (survives api-gateway restart)."""
    url = f"{_WORKER_REGISTRY}/internal/dev/assignments"
    try:
        with httpx.Client(timeout=5.0) as client:
            response = client.get(url)
            response.raise_for_status()
            body = response.json()
            items = body.get("items", body)
            return items if isinstance(items, list) else []
    except (httpx.HTTPError, OSError, RuntimeError):
        pass

    from edgemint.dev.worker_assignments import list_pending_assignments

    return list_pending_assignments()


def cancel_assignment_for_worker(*, assignment_id: str) -> None:
    """Prevent a cancelled dev task from being delivered or re-enqueued."""
    url = f"{_WORKER_REGISTRY}/internal/dev/assignments/{assignment_id}"
    try:
        with httpx.Client(timeout=5.0) as client:
            response = client.delete(url)
            response.raise_for_status()
            return
    except (httpx.HTTPError, OSError, RuntimeError):
        pass

    from edgemint.dev.worker_assignments import cancel_dev_assignment

    cancel_dev_assignment(assignment_id)
