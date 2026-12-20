from __future__ import annotations

import os
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from edgemint.consensus.event_log import log_event
from edgemint.dev import assignment_leases
from edgemint.dev.dev_public_urls import dev_api_public_base

_WORKER_MODEL_VERSION_ID = "mdv_gemma_4_e4b_it"

# Changes whenever this process starts. The queue is in memory, so a new id means "rebuild me".
BOOT_ID = f"boot_{secrets.token_hex(6)}"
_STARTED_AT = datetime.now(tz=UTC)

_pending: list[dict[str, Any]] = []
_completed: list[str] = []
# Workers that have actually received a task, and which of them failed it.
_delivered_devices: dict[str, set[str]] = {}
_in_flight_devices: dict[str, set[str]] = {}
_failed_devices: dict[str, dict[str, str]] = {}
_delivered_at: dict[str, dict[str, str]] = {}
# Assignments the portal cancelled, including ones a worker already claimed.
_cancelled_ids: set[str] = set()
_exclusive_device_public_id: str | None = (
    os.environ.get("EDGEMINT_DEV_PIN_DEVICE_ID") or None
)
# Phones that asked for work recently. A task is offered to one of them at random.
_seen_devices: dict[str, datetime] = {}
_reserved_device: dict[str, str] = {}
# Consensus slot assignments: each one is pinned to the device the server selected
# and is never offered to another phone.
_pinned_device: dict[str, str] = {}
_assignment_task: dict[str, str] = {}
_ONLINE_FOR = timedelta(seconds=90)
# A five-minute start or execution window is already in the past on a phone
# whose clock is ahead, so the phone rejects the task with START_TIMEOUT
# before the model can finish. Dev work is not capped at that window.
_ASSIGNMENT_WINDOW = timedelta(hours=24)


def _now() -> datetime:
    return datetime.now(tz=UTC)


def _qlog(level: str, code: str, message: str, **fields: Any) -> None:
    log_event(level, "queue", code, message, **fields)


def enqueue_dev_assignment(*, task_id: str, task_type: str) -> dict[str, Any]:
    for existing in _pending:
        if existing.get("taskId") == task_id or existing.get("assignmentId") == task_id:
            return existing
    # Dev uses one ID everywhere so portal and worker logs match.
    assignment_id = task_id
    api_base = dev_api_public_base()
    assignment = {
        "assignmentId": assignment_id,
        "attemptId": f"att_{secrets.token_hex(4)}",
        "revisionId": f"rev_{secrets.token_hex(4)}",
        "leaseToken": f"lease_{secrets.token_hex(8)}",
        "fenceToken": 1,
        "leaseExpiresAt": (_now() + _ASSIGNMENT_WINDOW).isoformat(),
        "taskType": task_type,
        "modelVersionId": _WORKER_MODEL_VERSION_ID,
        "inputManifestUrl": f"{api_base}/v1/dev/worker/tasks/{task_id}/input",
        "outputUploadUrl": f"{api_base}/v1/dev/worker/tasks/{task_id}/output",
        "startDeadlineAt": (_now() + _ASSIGNMENT_WINDOW).isoformat(),
        "executionDurationSeconds": int(_ASSIGNMENT_WINDOW.total_seconds()),
        "taskId": task_id,
    }
    _pending.append(assignment)
    _persist_lease(assignment, state="queued")
    _qlog(
        "info",
        "queue.enqueued",
        "single-worker task queued",
        outcome="success",
        task_id=task_id,
        assignment_id=assignment_id,
        taskType=task_type,
        pending=len(_pending),
    )
    return assignment


def enqueue_consensus_assignment(
    *,
    assignment_id: str,
    task_id: str,
    task_type: str,
    device_public_id: str,
    payload_sha256: str,
) -> dict[str, Any]:
    """Queue one consensus slot for exactly one selected device."""
    for existing in _pending:
        if existing.get("assignmentId") == assignment_id:
            return existing
    if assignment_id in _assignment_task:
        _qlog(
            "warn",
            "queue.consensus_already_delivered",
            "slot was already delivered once; not queued again",
            outcome="failure",
            task_id=task_id,
            assignment_id=assignment_id,
            device_public_id=device_public_id,
            error_code="CONSENSUS_ASSIGNMENT_ALREADY_DELIVERED",
        )
        raise ValueError("CONSENSUS_ASSIGNMENT_ALREADY_DELIVERED")
    api_base = dev_api_public_base()
    assignment = {
        "assignmentId": assignment_id,
        "attemptId": f"att_{secrets.token_hex(4)}",
        "revisionId": f"rev_{secrets.token_hex(4)}",
        "leaseToken": f"lease_{secrets.token_hex(8)}",
        "fenceToken": 1,
        "leaseExpiresAt": (_now() + _ASSIGNMENT_WINDOW).isoformat(),
        "taskType": task_type,
        "modelVersionId": _WORKER_MODEL_VERSION_ID,
        "inputManifestUrl": f"{api_base}/v1/dev/worker/tasks/{task_id}/input",
        "outputUploadUrl": f"{api_base}/v1/dev/worker/assignments/{assignment_id}/output",
        "startDeadlineAt": (_now() + _ASSIGNMENT_WINDOW).isoformat(),
        "executionDurationSeconds": int(_ASSIGNMENT_WINDOW.total_seconds()),
        "taskId": task_id,
        "taskPayloadSha256": payload_sha256,
        "executionContractVersion": "dev-assignment-v1",
    }
    _pinned_device[assignment_id] = device_public_id
    _assignment_task[assignment_id] = task_id
    _pending.append(assignment)
    slot = assignment_id.rsplit(".", 1)[-1] if "." in assignment_id else None
    _persist_lease(
        assignment,
        state="queued",
        device_public_id=device_public_id,
        slot=slot if slot in {"A", "B", "C"} else None,
        payload_sha256=payload_sha256,
    )
    _qlog(
        "info",
        "queue.consensus_enqueued",
        "consensus slot queued for its pinned phone",
        outcome="success",
        task_id=task_id,
        assignment_id=assignment_id,
        device_public_id=device_public_id,
        pending=len(_pending),
    )
    return assignment


def is_consensus_assignment(assignment_id: str) -> bool:
    return assignment_id in _pinned_device


def task_id_for_assignment(assignment_id: str) -> str:
    return _assignment_task.get(assignment_id, assignment_id)


def pinned_device_for(assignment_id: str) -> str | None:
    return _pinned_device.get(assignment_id)


def preferred_device_public_id() -> str | None:
    return _exclusive_device_public_id


def register_exclusive_device(device_public_id: str) -> None:
    global _exclusive_device_public_id
    env_pin = os.environ.get("EDGEMINT_DEV_PIN_DEVICE_ID")
    if env_pin:
        return
    if _exclusive_device_public_id is None:
        _exclusive_device_public_id = device_public_id


def clear_runtime_exclusive_device_pin() -> None:
    """Drop the first-claim dev pin so sync/reconcile can deliver to a new emulator."""
    global _exclusive_device_public_id
    if os.environ.get("EDGEMINT_DEV_PIN_DEVICE_ID"):
        return
    _exclusive_device_public_id = None


def _assignment_allowed_for_device(device_public_id: str | None) -> bool:
    pin = os.environ.get("EDGEMINT_DEV_PIN_DEVICE_ID") or _exclusive_device_public_id
    if pin is None:
        return True
    return device_public_id == pin


def clear_online_devices() -> None:
    _seen_devices.clear()
    _reserved_device.clear()


def online_devices_seen() -> dict[str, datetime]:
    online_device_ids()
    return dict(_seen_devices)


def note_online_device(device_public_id: str | None) -> None:
    device_id = (device_public_id or "").strip()
    if device_id:
        _seen_devices[device_id] = _now()


def online_device_ids() -> list[str]:
    cutoff = _now() - _ONLINE_FOR
    expired = [device_id for device_id, seen in _seen_devices.items() if seen < cutoff]
    for device_id in expired:
        del _seen_devices[device_id]
    return sorted(_seen_devices)


def choose_online_device(device_ids: list[str], requesting: str) -> str:
    """Pick one online phone. Tests replace this to keep the choice fixed."""
    del requesting
    return secrets.choice(device_ids)


def _pending_assignments() -> list[dict[str, Any]]:
    return [
        assignment
        for assignment in _pending
        if assignment["assignmentId"] not in _completed
    ]


def _task_id_of(assignment: dict[str, Any]) -> str:
    return str(assignment.get("taskId") or assignment["assignmentId"])


def _devices_running_a_task() -> set[str]:
    busy: set[str] = set()
    for devices in _in_flight_devices.values():
        busy.update(devices)
    return busy


def order_idle_phones(device_ids: list[str]) -> list[str]:
    """Shuffle idle phones so queued tasks are not always handed out in one order."""
    ordered = list(device_ids)
    secrets.SystemRandom().shuffle(ordered)
    return ordered


def _reserve_one_task_per_idle_phone(online: list[str]) -> None:
    """Each free phone can hold one queued task. Extra tasks stay unreserved."""
    busy = _devices_running_a_task()
    pending = [
        assignment
        for assignment in _pending_assignments()
        if assignment["assignmentId"] not in _pinned_device
    ]
    pending_ids = {_task_id_of(assignment) for assignment in pending}
    idle = [device_id for device_id in online if device_id not in busy]
    for task_id, device_id in list(_reserved_device.items()):
        if task_id not in pending_ids or device_id not in idle:
            _reserved_device.pop(task_id, None)
    reserved_phones = set(_reserved_device.values())
    free_phones = order_idle_phones(
        [device_id for device_id in idle if device_id not in reserved_phones]
    )
    for assignment in pending:
        task_id = _task_id_of(assignment)
        if task_id in _reserved_device:
            continue
        if not free_phones:
            break
        _reserved_device[task_id] = free_phones.pop(0)


def _pop_assignment(assignment_id: str) -> dict[str, Any] | None:
    for index, assignment in enumerate(_pending):
        if assignment["assignmentId"] != assignment_id:
            continue
        if assignment_id in _completed:
            return None
        _pending.pop(index)
        delivered_at = _now()
        assignment["leaseExpiresAt"] = (delivered_at + _ASSIGNMENT_WINDOW).isoformat()
        assignment["startDeadlineAt"] = (delivered_at + _ASSIGNMENT_WINDOW).isoformat()
        assignment["executionDurationSeconds"] = int(_ASSIGNMENT_WINDOW.total_seconds())
        return assignment
    return None


def claim_next_assignment(
    *,
    device_public_id: str | None = None,
    claim_exclusive: bool = False,
) -> dict[str, Any] | None:
    """Give each idle online phone one different queued task.

    Four queued tasks and four polling phones therefore run together.
    ``claim_exclusive`` no longer pins later tasks to the first phone.
    """
    del claim_exclusive
    if not _assignment_allowed_for_device(device_public_id):
        return None
    note_online_device(device_public_id)
    if device_public_id and device_public_id in _devices_running_a_task():
        return None
    if not _pending_assignments():
        return None
    if device_public_id:
        pinned = next(
            (
                assignment
                for assignment in _pending_assignments()
                if _pinned_device.get(assignment["assignmentId"]) == device_public_id
            ),
            None,
        )
        if pinned is not None:
            claimed = _pop_assignment(pinned["assignmentId"])
            if claimed is None:
                return None
            note_task_delivery(claimed["assignmentId"], device_public_id)
            _persist_lease(claimed, state="dispatched", device_public_id=device_public_id)
            _attach_upload_capability(claimed, device_public_id)
            _qlog(
                "info",
                "queue.consensus_claimed",
                "pinned slot handed to its phone",
                outcome="success",
                task_id=_task_id_of(claimed),
                assignment_id=str(claimed["assignmentId"]),
                device_public_id=device_public_id,
            )
            return claimed
        _reserve_one_task_per_idle_phone(online_device_ids())
        matched = next(
            (
                assignment
                for assignment in _pending_assignments()
                if _reserved_device.get(_task_id_of(assignment)) == device_public_id
            ),
            None,
        )
        if matched is None:
            return None
        assignment = _pop_assignment(matched["assignmentId"])
    else:
        assignment = pop_next_assignment()
    if assignment is None:
        return None
    task_id = _task_id_of(assignment)
    _reserved_device.pop(task_id, None)
    note_task_delivery(task_id, device_public_id)
    _persist_lease(assignment, state="dispatched", device_public_id=device_public_id)
    _attach_upload_capability(assignment, device_public_id)
    _qlog(
        "info",
        "queue.claimed",
        "single-worker task handed to a phone",
        outcome="success",
        task_id=task_id,
        assignment_id=str(assignment["assignmentId"]),
        device_public_id=device_public_id,
    )
    return assignment


def _attach_upload_capability(assignment: dict[str, Any], device_public_id: str | None) -> None:
    """Bind the result upload to this assignment and the server-resolved device."""
    from edgemint.security import assignment_capability

    device = (device_public_id or "").strip()
    if not device or not assignment_capability.capability_available():
        _qlog(
            "warn",
            "queue.capability_not_attached",
            "no upload capability minted (no device id or no signing key); the upload will be rejected",
            outcome="failure",
            task_id=_task_id_of(assignment),
            assignment_id=str(assignment["assignmentId"]),
            device_public_id=device or None,
            error_code="UPLOAD_CAPABILITY_UNAVAILABLE",
        )
        return
    token = assignment_capability.mint(
        assignment_id=str(assignment["assignmentId"]),
        task_id=_task_id_of(assignment),
        device_public_id=device,
        ttl=_ASSIGNMENT_WINDOW,
    )
    assignment["outputUploadUrl"] = assignment_capability.with_token(
        str(assignment["outputUploadUrl"]), token
    )


def note_task_delivery(task_id: str, device_id: str | None) -> None:
    """Remember a worker that received this task, until it reports a result."""
    recipient = (device_id or "").strip() or "unattributed"
    _delivered_devices.setdefault(task_id, set()).add(recipient)
    _in_flight_devices.setdefault(task_id, set()).add(recipient)
    _delivered_at.setdefault(task_id, {})[recipient] = _now().isoformat()


def record_worker_failure(
    *,
    task_id: str,
    device_id: str | None,
    error_code: str,
) -> bool:
    """Record one worker failure.

    Returns True only when every worker that received the task has failed and
    none of those deliveries are still running. A later worker that has not
    been given the task does not keep it queued.
    """
    delivered = _delivered_devices.setdefault(task_id, set())
    in_flight = _in_flight_devices.setdefault(task_id, set())
    resolved = (device_id or "").strip()
    if resolved and resolved not in delivered and len(in_flight) == 1:
        resolved = next(iter(in_flight))
    elif not resolved:
        resolved = next(iter(in_flight)) if len(in_flight) == 1 else "unattributed"
    delivered.add(resolved)
    in_flight.discard(resolved)
    _failed_devices.setdefault(task_id, {})[resolved] = error_code
    row = assignment_leases.lease_for(task_id)
    assignment_leases.record(
        assignment_leases.LeaseRow(
            assignment_id=task_id,
            task_id=task_id_for_assignment(task_id),
            state="failed",
            device_public_id=resolved,
            dispatched_at=None if row is None else row.dispatched_at,
            failed_at=datetime.now(tz=UTC),
            error_code=error_code[:96],
        )
    )
    mark_completed(task_id)
    failed_ids = set(_failed_devices.get(task_id, {}))
    all_failed = bool(delivered) and delivered <= failed_ids and not in_flight
    _qlog(
        "warn",
        "queue.worker_failure",
        "a phone reported a failed task",
        outcome="failure",
        task_id=task_id,
        device_public_id=resolved,
        error_code=error_code,
        allDeliveredFailed=all_failed,
        failedDevices=len(failed_ids),
    )
    return all_failed


def pop_next_assignment() -> dict[str, Any] | None:
    for assignment in list(_pending):
        if assignment["assignmentId"] in _pinned_device:
            continue
        _pending.remove(assignment)
        if assignment["assignmentId"] not in _completed:
            # Dev tasks may sit in the in-memory queue while a model installs
            # or an emulator sleeps. Deadlines begin at actual delivery.
            delivered_at = _now()
            assignment["leaseExpiresAt"] = (
                delivered_at + _ASSIGNMENT_WINDOW
            ).isoformat()
            assignment["startDeadlineAt"] = (
                delivered_at + _ASSIGNMENT_WINDOW
            ).isoformat()
            assignment["executionDurationSeconds"] = int(
                _ASSIGNMENT_WINDOW.total_seconds()
            )
            return assignment
    return None


def command_receipt(operation_id: str) -> dict[str, Any]:
    return {
        "operationId": operation_id,
        "accepted": True,
        "status": "accepted",
        "occurredAt": _now().isoformat(),
    }


def mark_started(assignment_id: str) -> None:
    """Phone acknowledged the assignment and started work."""
    row = assignment_leases.lease_for(assignment_id)
    now = datetime.now(tz=UTC)
    assignment_leases.record(
        assignment_leases.LeaseRow(
            assignment_id=assignment_id,
            task_id=task_id_for_assignment(assignment_id),
            state="running",
            device_public_id=None if row is None else row.device_public_id,
            acknowledged_at=now if row is None or row.acknowledged_at is None else row.acknowledged_at,
            started_at=now,
            dispatched_at=None if row is None else row.dispatched_at,
            lease_expires_at=None if row is None else row.lease_expires_at,
            session_id=None if row is None else row.session_id,
            slot=None if row is None else row.slot,
            task_type=None if row is None else row.task_type,
        )
    )


def mark_completed(assignment_id: str) -> None:
    _reserved_device.pop(assignment_id, None)
    # A finished task must not keep the phone busy, or the next task never arrives.
    _in_flight_devices.pop(assignment_id, None)
    row = assignment_leases.lease_for(assignment_id)
    if row is None or row.state not in assignment_leases.TERMINAL_STATES:
        assignment_leases.record(
            assignment_leases.LeaseRow(
                assignment_id=assignment_id,
                task_id=task_id_for_assignment(assignment_id),
                state="completed",
                device_public_id=None if row is None else row.device_public_id,
                dispatched_at=None if row is None else row.dispatched_at,
                completed_at=datetime.now(tz=UTC),
                session_id=None if row is None else row.session_id,
                slot=None if row is None else row.slot,
            )
        )
    if assignment_id not in _completed:
        _completed.append(assignment_id)
        _qlog(
            "info",
            "queue.completed",
            "assignment finished; its phone is free for the next task",
            outcome="success",
            assignment_id=assignment_id,
            task_id=task_id_for_assignment(assignment_id),
        )
    _pending[:] = [
        assignment
        for assignment in _pending
        if assignment["assignmentId"] != assignment_id
    ]


def cancel_dev_assignment(assignment_id: str) -> bool:
    existed = any(
        assignment["assignmentId"] == assignment_id for assignment in _pending
    ) or assignment_id in _in_flight_devices
    _cancelled_ids.add(assignment_id)
    _in_flight_devices.pop(assignment_id, None)
    row = assignment_leases.lease_for(assignment_id)
    assignment_leases.record(
        assignment_leases.LeaseRow(
            assignment_id=assignment_id,
            task_id=task_id_for_assignment(assignment_id),
            state="cancelled",
            device_public_id=None if row is None else row.device_public_id,
            dispatched_at=None if row is None else row.dispatched_at,
            cancelled_at=datetime.now(tz=UTC),
        )
    )
    _qlog(
        "info" if existed else "warn",
        "queue.cancelled",
        "assignment cancelled" if existed else "cancel for an assignment the queue does not hold",
        task_id=assignment_id,
        assignment_id=assignment_id,
        existed=existed,
    )
    mark_completed(assignment_id)
    for slot_id, task_id in list(_assignment_task.items()):
        if task_id == assignment_id and slot_id != assignment_id:
            existed = existed or slot_id in _in_flight_devices or any(
                item["assignmentId"] == slot_id for item in _pending
            )
            _cancelled_ids.add(slot_id)
            mark_completed(slot_id)
    return existed


def is_assignment_cancelled(assignment_id: str) -> bool:
    return assignment_id in _cancelled_ids


def list_pending_assignments() -> list[dict[str, Any]]:
    return [assignment for assignment in _pending if assignment["assignmentId"] not in _completed]


def task_ids_with_open_dev_assignments() -> frozenset[str]:
    """Task IDs that must not be re-enqueued by portal sync (queued, in-flight, or awaiting result)."""
    open_ids: set[str] = set()
    for assignment in _pending:
        if assignment["assignmentId"] in _completed:
            continue
        task_id = assignment.get("taskId") or assignment.get("assignmentId")
        if task_id:
            open_ids.add(str(task_id))
    for key in _in_flight_devices:
        if key not in _completed:
            open_ids.add(task_id_for_assignment(str(key)))
    for key in _delivered_devices:
        if key not in _completed and key not in _cancelled_ids:
            open_ids.add(task_id_for_assignment(str(key)))
    return frozenset(open_ids)


def _delivery_state(task_id: str, device_id: str) -> str:
    if device_id in _failed_devices.get(task_id, {}):
        return "failed"
    if task_id in _cancelled_ids:
        return "cancelled"
    if device_id in _in_flight_devices.get(task_id, set()):
        return "running"
    if task_id in _completed:
        return "completed"
    return "delivered"


def delivery_ledger() -> dict[str, list[dict[str, Any]]]:
    """Per task, every device that received it and how that delivery ended."""
    ledger: dict[str, list[dict[str, Any]]] = {}
    for task_id, devices in _delivered_devices.items():
        failures = _failed_devices.get(task_id, {})
        times = _delivered_at.get(task_id, {})
        ledger[task_id] = [
            {
                "deviceId": device_id,
                "state": _delivery_state(task_id, device_id),
                "errorCode": failures.get(device_id),
                "deliveredAt": times.get(device_id),
            }
            for device_id in sorted(devices)
        ]
    return ledger


def dev_assignment_state() -> dict[str, Any]:
    return {
        "bootId": BOOT_ID,
        "startedAt": _STARTED_AT.isoformat(),
        "exclusiveDeviceId": preferred_device_public_id(),
        "items": list_pending_assignments(),
        "activeTaskIds": sorted(task_ids_with_open_dev_assignments()),
        "deliveries": delivery_ledger(),
        "leases": [
            {
                "assignmentId": row.assignment_id,
                "taskId": row.task_id,
                "state": row.state,
                "deviceId": row.device_public_id,
                "leaseExpiresAt": None if row.lease_expires_at is None else row.lease_expires_at.isoformat(),
            }
            for row in assignment_leases.store().active()
        ],
    }


def restore_assignment_leases() -> dict[str, int]:
    """Rebuild the in-memory queue from durable leases after a registry restart."""
    assignment_leases.expire_stale()
    counts = {"queued": 0, "owned": 0, "skipped": 0}
    for row in assignment_leases.store().active():
        if row.assignment_id in _completed or row.assignment_id in _cancelled_ids:
            counts["skipped"] += 1
            continue
        if any(item["assignmentId"] == row.assignment_id for item in _pending) or row.assignment_id in _in_flight_devices:
            counts["skipped"] += 1
            continue
        assignment = _assignment_from_lease(row)
        if row.slot in {"A", "B", "C"} and row.device_public_id:
            _pinned_device[row.assignment_id] = row.device_public_id
            _assignment_task[row.assignment_id] = row.task_id
        if row.state == "queued":
            _pending.append(assignment)
            counts["queued"] += 1
            continue
        if row.state in assignment_leases.OWNED_STATES:
            if not row.device_public_id:
                # Uncertain owner: keep the lease, do not offer it to another phone.
                counts["owned"] += 1
                _qlog(
                    "warn",
                    "queue.lease_uncertain",
                    "owned assignment has no device; not reassigned",
                    task_id=row.task_id,
                    assignment_id=row.assignment_id,
                    error_code="ASSIGNMENT_OWNER_UNCERTAIN",
                )
                continue
            # The same phone may claim the same assignment again. A second upload is a duplicate.
            if row.slot in {"A", "B", "C"}:
                _pinned_device[row.assignment_id] = row.device_public_id
            else:
                _reserved_device[row.task_id] = row.device_public_id
            _pending.append(assignment)
            counts["owned"] += 1
            continue
        counts["skipped"] += 1
    if counts["queued"] or counts["owned"]:
        _qlog(
            "warn",
            "queue.leases_restored",
            "assignment leases restored after a registry restart",
            outcome="success",
            queued=counts["queued"],
            owned=counts["owned"],
        )
    return counts


def _assignment_from_lease(row: assignment_leases.LeaseRow) -> dict[str, Any]:
    api_base = dev_api_public_base()
    expires = (row.lease_expires_at or (_now() + _ASSIGNMENT_WINDOW)).isoformat()
    assignment = {
        "assignmentId": row.assignment_id,
        "attemptId": f"att_{secrets.token_hex(4)}",
        "revisionId": f"rev_{secrets.token_hex(4)}",
        "leaseToken": f"lease_{secrets.token_hex(8)}",
        "fenceToken": row.fence_token,
        "leaseExpiresAt": expires,
        "taskType": row.task_type or "text.direct",
        "modelVersionId": _WORKER_MODEL_VERSION_ID,
        "inputManifestUrl": f"{api_base}/v1/dev/worker/tasks/{row.task_id}/input",
        "outputUploadUrl": (
            f"{api_base}/v1/dev/worker/assignments/{row.assignment_id}/output"
            if row.slot
            else f"{api_base}/v1/dev/worker/tasks/{row.task_id}/output"
        ),
        "startDeadlineAt": expires,
        "executionDurationSeconds": int(_ASSIGNMENT_WINDOW.total_seconds()),
        "taskId": row.task_id,
    }
    if row.payload_sha256:
        assignment["taskPayloadSha256"] = row.payload_sha256
        assignment["executionContractVersion"] = "dev-assignment-v1"
    return assignment


def _persist_lease(
    assignment: dict[str, Any],
    *,
    state: str,
    device_public_id: str | None = None,
    slot: str | None = None,
    payload_sha256: str | None = None,
) -> None:
    now = _now()
    expires_raw = assignment.get("leaseExpiresAt")
    expires = datetime.fromisoformat(str(expires_raw)) if expires_raw else now + _ASSIGNMENT_WINDOW
    assignment_id = str(assignment["assignmentId"])
    previous = assignment_leases.lease_for(assignment_id)
    assignment_leases.record(
        assignment_leases.LeaseRow(
            assignment_id=assignment_id,
            task_id=_task_id_of(assignment),
            state=state,
            session_id=None if previous is None else previous.session_id,
            slot=slot or (None if previous is None else previous.slot),
            device_public_id=device_public_id or (None if previous is None else previous.device_public_id),
            lease_token_sha256=assignment_leases.token_digest(str(assignment.get("leaseToken") or "")),
            fence_token=int(assignment.get("fenceToken") or 1),
            lease_expires_at=expires,
            queued_at=now if previous is None else previous.queued_at,
            dispatched_at=now if state in assignment_leases.OWNED_STATES else (None if previous is None else previous.dispatched_at),
            task_type=str(assignment.get("taskType") or "") or None,
            payload_sha256=payload_sha256 or (None if previous is None else previous.payload_sha256),
        )
    )
