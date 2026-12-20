from __future__ import annotations

import os
from typing import Any

import httpx

from edgemint.consensus.event_log import log_event

_WORKER_REGISTRY = os.environ.get("EDGEMINT_WORKER_REGISTRY_URL", "http://worker-registry:8080").rstrip("/")


def _registry_unreachable(operation: str, exc: BaseException, **fields: Any) -> None:
    """worker-registry could not be reached; the caller falls back to local state, which a phone never polls."""
    log_event(
        "warn",
        "bridge",
        f"bridge.registry_unreachable.{operation}",
        f"worker-registry call failed ({operation}); using the local fallback",
        outcome="failure",
        exc=exc,
        throttle_seconds=30,
        **fields,
    )


def enqueue_assignment_for_worker(*, task_id: str, task_type: str) -> dict[str, Any]:
    """Push a dev assignment to worker-registry (separate container from api-gateway)."""
    url = f"{_WORKER_REGISTRY}/internal/dev/assignments"
    try:
        with httpx.Client(timeout=5.0) as client:
            response = client.post(url, json={"taskId": task_id, "taskType": task_type})
            response.raise_for_status()
            return response.json()
    except (httpx.HTTPError, OSError, RuntimeError) as exc:
        _registry_unreachable("enqueue", exc, task_id=task_id)

    from edgemint.dev.worker_assignments import enqueue_dev_assignment

    return enqueue_dev_assignment(task_id=task_id, task_type=task_type)


def dispatch_consensus_for_worker(*, session_id: str) -> dict[str, Any]:
    """Ask worker-registry to select three independent phones and queue their slots.

    worker-registry knows which phones are online, so selection runs there. A
    failure here leaves the session waiting; worker-registry retries until the
    selection deadline and never reduces the worker count.
    """
    url = f"{_WORKER_REGISTRY}/internal/dev/consensus/sessions/{session_id}/dispatch"
    try:
        with httpx.Client(timeout=5.0, trust_env=False) as client:
            response = client.post(url)
            response.raise_for_status()
            return response.json()
    except (httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
        _registry_unreachable("dispatch", exc, session_id=session_id)

    from edgemint.consensus.errors import ConsensusError
    from edgemint.dev import consensus_bridge

    try:
        return consensus_bridge.dispatch(session_id)
    except ConsensusError as exc:
        return {"status": "dispatch_deferred", "code": exc.code}


def clear_exclusive_device_pin_on_worker_registry() -> None:
    """Clear dev assignment pin in worker-registry (separate in-memory state from api-gateway)."""
    url = f"{_WORKER_REGISTRY}/internal/dev/clear-exclusive-device-pin"
    try:
        with httpx.Client(timeout=5.0) as client:
            response = client.post(url)
            response.raise_for_status()
    except (httpx.HTTPError, OSError, RuntimeError) as exc:
        _registry_unreachable("clear_pin", exc)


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
    except (httpx.HTTPError, OSError, RuntimeError) as exc:
        _registry_unreachable("open_task_ids", exc)

    from edgemint.dev.worker_assignments import task_ids_with_open_dev_assignments

    return set(task_ids_with_open_dev_assignments())


def fetch_open_assignment_task_ids_or_none() -> set[str] | None:
    """Same as ``fetch_open_assignment_task_ids_from_worker`` but ``None`` when the registry cannot be read.

    The local fallback of the other function is the api-gateway's own (empty) queue. Queue recovery
    must not treat that as "nothing is queued".
    """
    url = f"{_WORKER_REGISTRY}/internal/dev/assignments"
    try:
        with httpx.Client(timeout=5.0, trust_env=False) as client:
            response = client.get(url)
            response.raise_for_status()
            body = response.json()
    except (httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
        _registry_unreachable("open_task_ids", exc)
        return None
    active = body.get("activeTaskIds") if isinstance(body, dict) else None
    if not isinstance(active, list):
        return None
    return {str(task_id) for task_id in active if task_id}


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
    except (httpx.HTTPError, OSError, RuntimeError) as exc:
        _registry_unreachable("pending_assignments", exc)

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
    except (httpx.HTTPError, OSError, RuntimeError) as exc:
        _registry_unreachable("cancel", exc, assignment_id=assignment_id)

    from edgemint.dev.worker_assignments import cancel_dev_assignment

    cancel_dev_assignment(assignment_id)


def fetch_delivered_assignment_ids_from_worker() -> set[str] | None:
    """Assignment ids (slot ids for consensus) a phone has received. ``None`` when the registry is unreachable."""
    url = f"{_WORKER_REGISTRY}/internal/dev/assignments"
    try:
        with httpx.Client(timeout=3.0, trust_env=False) as client:
            response = client.get(url)
            response.raise_for_status()
            body = response.json()
    except (httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
        _registry_unreachable("deliveries", exc)
        return None
    deliveries = body.get("deliveries") if isinstance(body, dict) else None
    ids = {str(key) for key, rows in deliveries.items() if rows} if isinstance(deliveries, dict) else set()
    try:
        from edgemint.dev.assignment_leases import delivered_assignment_ids

        ids.update(delivered_assignment_ids())
    except Exception:
        # The durable ledger is the conservative fallback. If it cannot be read, keep the
        # registry view; an empty registry view after a restart is handled by the caller.
        pass
    return ids
