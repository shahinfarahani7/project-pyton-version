from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from edgemint.billing.customer_fibon_store import Balance, Reservation, fibon_store
from edgemint.security.api_key_directory import ApiKeyError
from edgemint.security.api_key_directory import directory as api_key_directory

DEV_ORGANIZATION_ID = UUID("00000000-0000-0000-0000-000000000001")
DEV_PRINCIPAL_ID = UUID("00000000-0000-0000-0000-00000000000a")
DEV_WORKSPACE_PRIMARY = UUID("00000000-0000-0000-0000-00000000000b")
DEV_WORKSPACE_STAGING = UUID("00000000-0000-0000-0000-00000000000c")

DEV_WORKSPACE_IDS = frozenset({DEV_WORKSPACE_PRIMARY, DEV_WORKSPACE_STAGING})

WORKER_MODEL_VERSION_ID = "mdv_qwen2_5_1_5b"

PAGE = {"limit": 25, "hasMore": False}

_PREVIEW_INPUT_CHARS = 2000
_PREVIEW_RESULT_CHARS = 500
_MAX_STORED_TEXT_CHARS = 32_000

_created_tasks: dict[UUID, list[dict[str, Any]]] = {}
_private_workspace_ids: set[UUID] = set()
_portal_tasks_hydrated = False


def _hydrate_portal_tasks() -> None:
    """Load chat tasks saved in Postgres once per process."""
    global _portal_tasks_hydrated
    if _portal_tasks_hydrated:
        return
    from edgemint.dev import portal_chat_tasks

    if not portal_chat_tasks.database_configured():
        _portal_tasks_hydrated = True
        return
    loaded = portal_chat_tasks.load_all()
    for workspace_id, tasks in loaded.items():
        bucket = _created_tasks.setdefault(workspace_id, [])
        known = {task["id"] for task in bucket}
        for task in tasks:
            if task["id"] not in known:
                bucket.append(task)
                known.add(task["id"])
    _portal_tasks_hydrated = True


def _save_portal_task(workspace_id: UUID, task: dict[str, Any]) -> None:
    from edgemint.dev import portal_chat_tasks

    if portal_chat_tasks.database_configured():
        portal_chat_tasks.save(workspace_id, task)


def _delete_portal_tasks(workspace_id: UUID) -> None:
    from edgemint.dev import portal_chat_tasks

    if portal_chat_tasks.database_configured():
        portal_chat_tasks.delete_workspace(workspace_id)


def register_private_workspace(workspace_id: UUID) -> None:
    """Mark a signup workspace as billable. Its credit is the monthly free allowance; nothing is granted."""
    if workspace_id in DEV_WORKSPACE_IDS:
        return
    _private_workspace_ids.add(workspace_id)


def forget_private_workspace(workspace_id: UUID) -> None:
    from edgemint.billing.customer_fibon_store import memory_store

    _private_workspace_ids.discard(workspace_id)
    memory_store.forget_workspace(workspace_id)
    _created_tasks.pop(workspace_id, None)
    _delete_portal_tasks(workspace_id)
    from edgemint.dev import portal_files

    portal_files.forget_workspace(workspace_id)


def is_private_workspace(workspace_id: UUID) -> bool:
    return workspace_id in _private_workspace_ids


def _billing_ready(workspace_id: UUID) -> bool:
    return workspace_id in DEV_WORKSPACE_IDS or workspace_id in _private_workspace_ids


def monthly_allowance_for(workspace_id: UUID) -> int | None:
    """Monthly free FIBON for a billable workspace; None skips the monthly roll for other workspaces."""
    from edgemint.billing.platform_settings import current_settings

    return current_settings().monthly_free_fibon_atomic if _billing_ready(workspace_id) else None


def _now() -> datetime:
    return datetime.now(tz=UTC)


def _balance(workspace_id: UUID) -> Balance:
    allowance = monthly_allowance_for(workspace_id)
    return fibon_store().balance(workspace_id, monthly_allowance=allowance, now=_now())


def fibonai_available(workspace_id: UUID) -> int:
    return _balance(workspace_id).available


def fibonai_reserved(workspace_id: UUID) -> int:
    return _balance(workspace_id).reserved


def fibonai_reservation(task_id: str) -> Reservation | None:
    return fibon_store().reservation(task_id)


def _reserve_task_fibonai(workspace_id: UUID, task: dict[str, Any], quote: Any = None) -> None:
    from edgemint.billing.platform_settings import portal_task_quote

    quote = quote or portal_task_quote()
    fibon_store().reserve(
        workspace_id,
        str(task["id"]),
        quote,
        monthly_allowance=monthly_allowance_for(workspace_id),
        now=_now(),
    )
    task["fibonaiDifficultyGrade"] = quote.difficulty_grade
    task["fibonaiChargeAtomic"] = quote.charge_atomic
    task["fibonaiWorkerRewardAtomic"] = quote.worker_reward_atomic
    task["fibonaiTreasuryAtomic"] = quote.treasury_atomic
    task["fibonaiSettlement"] = "reserved"


def _settle_task_fibonai(workspace_id: UUID, task: dict[str, Any], status: str) -> None:
    if task.get("fibonaiSettlement") != "reserved":
        return
    # A consensus task is settled only through its immutable settlement plan.
    if task.get("consensusSessionId"):
        return
    receipt = fibon_store().settle(
        workspace_id,
        str(task["id"]),
        status,
        monthly_allowance=monthly_allowance_for(workspace_id),
        now=_now(),
    )
    if receipt is None or receipt.status == "reserved":
        return
    task["fibonaiSettlement"] = "spent" if receipt.status == "spent" else "refunded"


def _now_iso() -> str:
    return datetime.now(tz=UTC).isoformat()


def _task_row(
    *,
    task_id: str,
    task_type: str,
    lifecycle_status: str,
    execution_status: str,
    version: int,
    created_at: str,
    updated_at: str | None = None,
    assignment_id: str | None = None,
) -> dict[str, Any]:
    row = {
        "id": task_id,
        "taskType": task_type,
        "lifecycleStatus": lifecycle_status,
        "executionStatus": execution_status,
        "version": version,
        "createdAt": created_at,
        "updatedAt": updated_at or created_at,
    }
    if assignment_id is not None:
        row["assignmentId"] = assignment_id
    return row


def is_dev_principal(principal_id: UUID) -> bool:
    return principal_id == DEV_PRINCIPAL_ID


def dev_principal() -> dict[str, Any]:
    return {
        "id": str(DEV_PRINCIPAL_ID),
        "displayName": "Dev User",
        "email": "dev-user@edgemint.local",
        "subject": "dev-user@edgemint.local",
    }


def dev_workspaces() -> list[dict[str, Any]]:
    return [
        {
            "id": str(DEV_WORKSPACE_PRIMARY),
            "name": "Primary workspace",
            "environment": "production",
            "status": "active",
            "version": 1,
        },
        {
            "id": str(DEV_WORKSPACE_STAGING),
            "name": "Staging workspace",
            "environment": "staging",
            "status": "active",
            "version": 1,
        },
    ]


def _seeded_tasks(workspace_id: UUID) -> list[dict[str, Any]]:
    if workspace_id == DEV_WORKSPACE_PRIMARY:
        return [
            _task_row(
                task_id="tsk_dev_ocr_running",
                task_type="document.ocr",
                lifecycle_status="running",
                execution_status="in_progress",
                version=2,
                created_at="2026-07-27T08:15:00+00:00",
                updated_at="2026-07-28T09:40:00+00:00",
            ),
            _task_row(
                task_id="tsk_dev_nlp_done",
                task_type="text.summarize",
                lifecycle_status="succeeded",
                execution_status="completed",
                version=1,
                created_at="2026-07-25T14:30:00+00:00",
                updated_at="2026-07-26T11:05:00+00:00",
            ),
            _task_row(
                task_id="tsk_dev_vision_queued",
                task_type="image.classify",
                lifecycle_status="queued",
                execution_status="pending",
                version=1,
                created_at="2026-07-28T16:00:00+00:00",
            ),
        ]
    if workspace_id == DEV_WORKSPACE_STAGING:
        return [
            _task_row(
                task_id="tsk_dev_staging_draft",
                task_type="document.ocr",
                lifecycle_status="draft",
                execution_status="not_started",
                version=1,
                created_at="2026-07-24T07:20:00+00:00",
            ),
        ]
    return []


def _tasks_for_workspace(workspace_id: UUID) -> list[dict[str, Any]]:
    _hydrate_portal_tasks()
    tasks = _seeded_tasks(workspace_id) + _created_tasks.get(workspace_id, [])
    known_ids = {task["id"] for task in tasks}
    for assignment in _reconcile_worker_pending_tasks():
        task_id = assignment.get("taskId") or assignment.get("assignmentId")
        if not task_id or task_id in known_ids:
            continue
        tasks.append(
            _task_row(
                task_id=task_id,
                task_type=assignment["taskType"],
                lifecycle_status="queued",
                execution_status="pending",
                version=1,
                created_at=_now_iso(),
                assignment_id=task_id,
            )
        )
        known_ids.add(task_id)
    _sync_pending_tasks_to_worker_queue(_created_tasks.get(workspace_id, []))
    tasks.sort(key=lambda task: task.get("createdAt", ""), reverse=True)
    return tasks


def _sync_pending_tasks_to_worker_queue(tasks: list[dict[str, Any]]) -> dict[str, int]:
    """Put pending portal tasks back on the worker queue. Returns counts of what was done."""
    from edgemint.consensus.event_log import log_event
    from edgemint.dev import queue_recovery, worker_task_inputs
    from edgemint.dev.assignment_bridge import (
        enqueue_assignment_for_worker,
        fetch_open_assignment_task_ids_or_none,
    )

    counts = {"requeued": 0, "inputLost": 0, "skippedRegistryDown": 0}
    try:
        open_ids = fetch_open_assignment_task_ids_or_none()
    except Exception:
        open_ids = None
    if open_ids is None:
        # Enqueueing without knowing what the registry already holds would queue duplicates.
        counts["skippedRegistryDown"] = 1
        return counts

    for task in tasks:
        decision = queue_recovery.decide(task, open_ids, has_task_input=worker_task_inputs.has_task_input)
        task_id = str(task.get("id") or "")
        if decision == "skip":
            continue
        if decision == "input_lost":
            counts["inputLost"] += 1
            log_event(
                "error",
                "queue",
                "queue.input_lost",
                "uploaded input did not survive a restart; the task is failed instead of running on a sample",
                outcome="failure",
                task_id=task_id,
                error_code=queue_recovery.INPUT_LOST_CODE,
                taskType=task.get("taskType"),
            )
            update_dev_task_execution(
                task_id,
                lifecycle_status="failed",
                execution_status="failed",
                failure_reason_code=queue_recovery.INPUT_LOST_CODE,
                failure_reason=queue_recovery.INPUT_LOST_REASON,
            )
            continue
        enqueue_assignment_for_worker(task_id=task_id, task_type=str(task["taskType"]))
        open_ids.add(task_id)
        counts["requeued"] += 1
        log_event(
            "info",
            "queue",
            "queue.requeued_after_restart",
            "pending portal task put back on the worker queue",
            outcome="success",
            task_id=task_id,
            taskType=task.get("taskType"),
        )
    return counts


def sync_all_pending_tasks_to_worker() -> dict[str, int]:
    from edgemint.dev import worker_assignments, worker_task_inputs
    from edgemint.dev.assignment_bridge import (
        clear_exclusive_device_pin_on_worker_registry,
        fetch_pending_assignments_from_worker,
    )

    worker_assignments.clear_runtime_exclusive_device_pin()
    clear_exclusive_device_pin_on_worker_registry()
    _hydrate_portal_tasks()

    total = {"requeued": 0, "inputLost": 0, "skippedRegistryDown": 0}
    for workspace_id in set(DEV_WORKSPACE_IDS) | set(_created_tasks):
        counts = _sync_pending_tasks_to_worker_queue(_created_tasks.get(workspace_id, []))
        for key, value in counts.items():
            total[key] += value

    for assignment in fetch_pending_assignments_from_worker():
        task_id = assignment.get("taskId") or assignment.get("assignmentId")
        task_type = assignment.get("taskType")
        if task_id and task_type:
            worker_task_inputs.ensure_registered(task_id=task_id, task_type=task_type)
    return total


def _reconcile_worker_pending_tasks() -> list[dict[str, Any]]:
    from edgemint.dev.assignment_bridge import fetch_pending_assignments_from_worker

    try:
        return fetch_pending_assignments_from_worker()
    except Exception:
        return []


def dev_tasks(workspace_id: UUID) -> dict[str, Any]:
    return {"items": _tasks_for_workspace(workspace_id), "page": PAGE}


def dev_task(workspace_id: UUID, task_id: str) -> dict[str, Any] | None:
    for task in _tasks_for_workspace(workspace_id):
        if task["id"] == task_id:
            return task
    return None


_MONITOR_TASK_FIELDS = (
    "id",
    "taskType",
    "lifecycleStatus",
    "executionStatus",
    "version",
    "createdAt",
    "updatedAt",
    "assignmentId",
    "failureReasonCode",
    "fibonaiChargeAtomic",
    "fibonaiWorkerRewardAtomic",
    "fibonaiSettlement",
)


def monitor_task_rows() -> list[dict[str, Any]]:
    """Task metadata across every dev workspace, without customer input or results."""
    _hydrate_portal_tasks()
    rows: list[dict[str, Any]] = []
    for workspace_id in sorted({*DEV_WORKSPACE_IDS, *_created_tasks}, key=str):
        for task in _tasks_for_workspace(workspace_id):
            row = {key: task[key] for key in _MONITOR_TASK_FIELDS if key in task}
            row["workspaceId"] = str(workspace_id)
            rows.append(row)
    return rows


def created_task_row(task_id: str) -> dict[str, Any] | None:
    """The stored row for a portal-created task, without reconciling with worker-registry."""
    _hydrate_portal_tasks()
    for tasks in _created_tasks.values():
        for task in tasks:
            if task["id"] == task_id:
                return task
    return None


def is_consensus_task(task_id: str) -> bool:
    row = created_task_row(task_id)
    return bool(row and row.get("consensusSessionId"))


def open_consensus_task_ids() -> list[str]:
    _hydrate_portal_tasks()
    return [
        task["id"]
        for tasks in _created_tasks.values()
        for task in tasks
        if task.get("consensusSessionId")
        and task.get("lifecycleStatus") not in {"succeeded", "failed", "cancelled", "expired"}
    ]


def find_task_workspace(task_id: str) -> UUID | None:
    _hydrate_portal_tasks()
    for workspace_id, tasks in _created_tasks.items():
        if any(task["id"] == task_id for task in tasks):
            return workspace_id
    for workspace_id in DEV_WORKSPACE_IDS:
        if any(task["id"] == task_id for task in _seeded_tasks(workspace_id)):
            return workspace_id
    return None


def _notify_task_event(workspace_id: UUID, task_id: str, event: str) -> None:
    from edgemint.dev import task_events, task_type_catalog

    task = dev_task(workspace_id, task_id)
    if task is None:
        return
    task_events.publish_task_event(
        workspace_id,
        event=event,
        task_id=task_id,
        task=task_type_catalog.enrich_task_row(dict(task)),
    )


def create_dev_task(
    workspace_id: UUID,
    *,
    task_type: str,
    input_text: str | None = None,
    instructions: str | None = None,
    file_name: str | None = None,
    file_mime: str | None = None,
    file_bytes: bytes | None = None,
    summarize_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from edgemint.dev import consensus_bridge
    from edgemint.dev.assignment_bridge import enqueue_assignment_for_worker

    if file_bytes:
        from edgemint.dev import portal_files

        portal_files.ensure_capacity(workspace_id, additional_bytes=len(file_bytes))
    use_consensus = consensus_bridge.consensus_applies(task_type)

    task = _task_row(
        task_id=f"tsk_dev_{secrets.token_hex(4)}",
        task_type=task_type,
        lifecycle_status="queued",
        execution_status="pending",
        version=1,
        created_at=_now_iso(),
    )
    if input_text or instructions or file_bytes:
        task["inputLabel"] = file_name or (
            "Pasted text" if input_text and not file_bytes else "Customer upload"
        )
        if input_text and input_text.strip():
            full_input = input_text.strip()[:_MAX_STORED_TEXT_CHARS]
            task["inputText"] = full_input
            task["inputPreview"] = full_input[:_PREVIEW_INPUT_CHARS]
        if instructions and instructions.strip():
            task["instructions"] = instructions.strip()[:_MAX_STORED_TEXT_CHARS]
        if file_bytes and not (input_text and input_text.strip()):
            # The upload lives only in the input spool; a restart that loses it must fail the task, not run a sample.
            task["inputUploadRequired"] = True
        task["inputSource"] = {
            "input_text": input_text,
            "instructions": instructions,
            "file_name": file_name,
            "file_mime": file_mime,
            "file_bytes": None,
        }
    if summarize_options:
        task["summarizeOptions"] = dict(summarize_options)
    _reserve_task_fibonai(workspace_id, task, consensus_bridge.consensus_quote() if use_consensus else None)
    _created_tasks.setdefault(workspace_id, []).append(task)
    from edgemint.dev import worker_task_inputs

    try:
        worker_task_inputs.register_task(
            task_id=task["id"],
            task_type=task_type,
            input_text=input_text,
            instructions=instructions,
            file_name=file_name,
            file_mime=file_mime,
            file_bytes=file_bytes,
            summarize_options=summarize_options,
            workspace_id=workspace_id,
        )
        # The upload lives in the input spool. Do not keep a second copy on the task row.
        task.pop("inputSource", None)
        if use_consensus:
            session = consensus_bridge.open_for_task(task, workspace_id)
            task["consensusSessionId"] = session.session_id
        else:
            enqueue_assignment_for_worker(task_id=task["id"], task_type=task_type)
        if file_bytes:
            from edgemint.dev import portal_files

            portal_files.remember_file(
                workspace_id,
                task_id=task["id"],
                role="input",
                name=file_name or "upload",
                size_bytes=len(file_bytes),
                content_type=file_mime or "application/octet-stream",
                created_at=task["createdAt"],
            )
        task["assignmentId"] = task["id"]
        _save_portal_task(workspace_id, task)
    except Exception:
        worker_task_inputs.release_task_input(task["id"])
        _created_tasks[workspace_id].remove(task)
        if task.pop("consensusSessionId", None):
            consensus_bridge.abort_before_dispatch(task["id"])
        _settle_task_fibonai(workspace_id, task, "failed")
        raise
    if use_consensus:
        from edgemint.dev.assignment_bridge import dispatch_consensus_for_worker

        # Too few eligible workers is a normal waiting state; worker-registry retries until the deadline.
        dispatch_consensus_for_worker(session_id=task["consensusSessionId"])
    _notify_task_event(workspace_id, task["id"], "task.created")
    return task


def clear_task_result_artifact(task_id: str) -> None:
    _hydrate_portal_tasks()
    for workspace_id, tasks in _created_tasks.items():
        for task in tasks:
            if task["id"] == task_id:
                task.pop("resultArtifactUrl", None)
                task.pop("resultMimeType", None)
                _save_portal_task(workspace_id, task)
                return


def dev_task_by_id(task_id: str) -> dict[str, Any] | None:
    workspace_id = find_task_workspace(task_id)
    if workspace_id is None:
        return None
    return dev_task(workspace_id, task_id)


def reject_dev_task_output(
    task_id: str,
    *,
    reason_code: str,
    reason_detail: str,
) -> bool:
    """Persist terminal failure when worker output is rejected.

    Returns False when the task already succeeded (accepted result must not be downgraded).
    """
    task = dev_task_by_id(task_id)
    if task is None:
        return False
    if task["lifecycleStatus"] == "succeeded":
        return False
    if task["lifecycleStatus"] in {"failed", "cancelled", "expired"}:
        return True
    update_dev_task_execution(
        task_id,
        lifecycle_status="failed",
        execution_status="failed",
        failure_reason_code=reason_code,
        failure_reason=reason_detail,
    )
    return True


def cancel_dev_task(workspace_id: UUID, task_id: str) -> dict[str, Any] | None:
    from edgemint.dev.assignment_bridge import cancel_assignment_for_worker

    _hydrate_portal_tasks()
    task = next(
        (
            item
            for item in _created_tasks.get(workspace_id, [])
            if item["id"] == task_id
        ),
        None,
    )
    if task is None:
        return None
    if task["lifecycleStatus"] in {"succeeded", "failed", "cancelled", "expired"}:
        return task

    task["lifecycleStatus"] = "cancelled"
    task["executionStatus"] = "cancelled"
    task["updatedAt"] = _now_iso()
    task["version"] = int(task.get("version", 0)) + 1
    if task.get("consensusSessionId"):
        from edgemint.dev import consensus_bridge

        consensus_bridge.cancel_for_task(task_id)
    _settle_task_fibonai(workspace_id, task, "cancelled")
    cancel_assignment_for_worker(assignment_id=task_id)
    from edgemint.dev import worker_task_inputs

    worker_task_inputs.release_task_input(task_id)
    _save_portal_task(workspace_id, task)
    _notify_task_event(workspace_id, task_id, "task.cancelled")
    return task


def update_dev_task_execution(
    task_id: str,
    *,
    lifecycle_status: str,
    execution_status: str,
    result_preview: str | None = None,
    result_text: str | None = None,
    result_artifact_url: str | None = None,
    result_mime_type: str | None = None,
    failure_reason_code: str | None = None,
    failure_reason: str | None = None,
    model_transcript: str | None = None,
) -> bool:
    _hydrate_portal_tasks()
    updated = False
    workspace_id: UUID | None = None
    for ws_id, tasks in _created_tasks.items():
        for task in tasks:
            if task["id"] == task_id:
                workspace_id = ws_id
                task["lifecycleStatus"] = lifecycle_status
                task["executionStatus"] = execution_status
                task["updatedAt"] = _now_iso()
                if result_text is not None:
                    stored = result_text[:_MAX_STORED_TEXT_CHARS]
                    task["resultText"] = stored
                    task["resultPreview"] = stored[:_PREVIEW_RESULT_CHARS]
                elif result_preview is not None:
                    stored = result_preview[:_MAX_STORED_TEXT_CHARS]
                    task["resultText"] = stored
                    task["resultPreview"] = stored[:_PREVIEW_RESULT_CHARS]
                if model_transcript is not None:
                    task["modelTranscript"] = model_transcript[:_MAX_STORED_TEXT_CHARS]
                if result_artifact_url is not None:
                    task["resultArtifactUrl"] = result_artifact_url
                if result_mime_type is not None:
                    task["resultMimeType"] = result_mime_type
                if failure_reason_code is not None:
                    task["failureReasonCode"] = failure_reason_code
                if failure_reason is not None:
                    task["failureReason"] = failure_reason[:500]
                _settle_task_fibonai(ws_id, task, lifecycle_status)
                _save_portal_task(ws_id, task)
                updated = True
    for ws_id in (DEV_WORKSPACE_PRIMARY, DEV_WORKSPACE_STAGING):
        for task in _seeded_tasks(ws_id):
            if task["id"] == task_id:
                workspace_id = ws_id
                task["lifecycleStatus"] = lifecycle_status
                task["executionStatus"] = execution_status
                task["updatedAt"] = _now_iso()
                if result_text is not None:
                    stored = result_text[:_MAX_STORED_TEXT_CHARS]
                    task["resultText"] = stored
                    task["resultPreview"] = stored[:_PREVIEW_RESULT_CHARS]
                elif result_preview is not None:
                    stored = result_preview[:_MAX_STORED_TEXT_CHARS]
                    task["resultText"] = stored
                    task["resultPreview"] = stored[:_PREVIEW_RESULT_CHARS]
                if model_transcript is not None:
                    task["modelTranscript"] = model_transcript[:_MAX_STORED_TEXT_CHARS]
                if result_artifact_url is not None:
                    task["resultArtifactUrl"] = result_artifact_url
                if result_mime_type is not None:
                    task["resultMimeType"] = result_mime_type
                if failure_reason_code is not None:
                    task["failureReasonCode"] = failure_reason_code
                if failure_reason is not None:
                    task["failureReason"] = failure_reason[:500]
                _settle_task_fibonai(ws_id, task, lifecycle_status)
                updated = True
    if updated and lifecycle_status in {"succeeded", "failed", "cancelled", "expired"}:
        from edgemint.dev import worker_task_inputs

        worker_task_inputs.release_task_input(task_id)
    if updated and workspace_id is not None:
        _notify_task_event(workspace_id, task_id, "task.updated")
    return updated


_TERMINAL_PORTAL_LIFECYCLE = frozenset(
    {"succeeded", "completed", "failed", "cancelled", "canceled", "expired"}
)


def mark_dev_task_running(task_id: str) -> bool:
    """Show a submitted task as running once a worker is executing it.

    Returns False when the portal has no such task. A finished task stays
    finished, and a task that is already running does not emit another event.
    """
    task = dev_task_by_id(task_id)
    if task is None:
        return False
    status = str(task.get("lifecycleStatus") or "").lower()
    if status in _TERMINAL_PORTAL_LIFECYCLE or status == "running":
        return True
    return update_dev_task_execution(
        task_id,
        lifecycle_status="running",
        execution_status="running",
    )


def sync_portal_tasks_running_from_workers() -> None:
    """Reflect tasks a worker is already executing as running in the portal."""
    from edgemint.dev.assignment_bridge import fetch_running_task_ids_from_worker

    for task_id in fetch_running_task_ids_from_worker():
        mark_dev_task_running(task_id)


def dev_webhooks(workspace_id: UUID) -> dict[str, Any]:
    if workspace_id == DEV_WORKSPACE_PRIMARY:
        items = [
            {"id": "wh_dev_primary_tasks", "status": "active", "version": 1},
            {"id": "wh_dev_primary_billing", "status": "paused", "version": 2},
        ]
    elif workspace_id == DEV_WORKSPACE_STAGING:
        items = [{"id": "wh_dev_staging", "status": "active", "version": 1}]
    else:
        items = []
    return {"items": items, "page": PAGE}


_TASK_API_KEY_SCOPES = ["customer.tasks:read", "customer.tasks:write"]


def issue_dev_api_key(workspace_id: UUID, *, name: str) -> dict[str, Any]:
    """Issue a workspace task key. The raw secret is returned only from this call."""
    try:
        return api_key_directory.create(
            workspace_id=workspace_id,
            principal_id=DEV_PRINCIPAL_ID,
            name=name,
            scopes=_TASK_API_KEY_SCOPES,
            expires_at=None,
            allowed_cidrs=[],
            idempotency_key=f"fixture-{secrets.token_hex(16)}",
        )
    except ApiKeyError as exc:
        raise ValueError(exc.code) from exc


def revoke_dev_api_key(workspace_id: UUID, key_id: str) -> dict[str, Any] | None:
    try:
        return api_key_directory.revoke(
            workspace_id=workspace_id,
            principal_id=DEV_PRINCIPAL_ID,
            key_id=key_id,
            idempotency_key=f"fixture-revoke-{secrets.token_hex(16)}",
        )
    except ApiKeyError as exc:
        if exc.code == "API_KEY_NOT_FOUND":
            return None
        raise ValueError(exc.code) from exc


def authenticate_dev_api_key(raw_secret: str) -> dict[str, Any] | None:
    decision = api_key_directory.authenticate(raw_secret, client_ip=None)
    if decision is None or decision.denied_code is not None:
        return None
    return {
        "id": decision.key_id,
        "workspaceId": decision.workspace_id,
        "scopes": decision.scopes,
        "status": "active",
    }


def dev_api_keys(workspace_id: UUID) -> dict[str, Any]:
    if workspace_id == DEV_WORKSPACE_PRIMARY:
        items: list[dict[str, Any]] = [
            {"id": "key_dev_primary_live", "status": "active", "version": 3},
            {"id": "key_dev_primary_ro", "status": "active", "version": 1},
        ]
    elif workspace_id == DEV_WORKSPACE_STAGING:
        items = [{"id": "key_dev_staging", "status": "active", "version": 1}]
    else:
        items = []
    issued = api_key_directory.list_public(workspace_id)["items"]
    return {"items": [*items, *issued], "page": PAGE}


def dev_usage(workspace_id: UUID) -> dict[str, Any]:
    period = datetime.now(tz=UTC).strftime("%Y-%m")
    _hydrate_portal_tasks()
    tasks = _created_tasks.get(workspace_id, [])
    submitted = [task for task in tasks if str(task.get("createdAt") or "").startswith(period)]
    status = "ready" if _billing_ready(workspace_id) else "empty"
    return {
        "status": status,
        "period": period,
        "taskCount": len(submitted),
        "computeFibonAtomic": fibon_store().spent_in_period(workspace_id, period),
    }


def dev_credit_balance(workspace_id: UUID) -> dict[str, Any]:
    from edgemint.billing.platform_settings import current_settings, portal_task_quote
    from edgemint.economy.fibonai_token import cached_economy

    settings = current_settings()
    quote = portal_task_quote(settings)
    balance = _balance(workspace_id)
    fibonai = {
        "availableFibonAtomic": balance.available,
        "reservedFibonAtomic": balance.reserved,
        "freeAvailableFibonAtomic": balance.free_available,
        "paidAvailableFibonAtomic": balance.paid_available,
        "monthlyFreeFibonAtomic": settings.monthly_free_fibon_atomic,
        "freePeriodMonth": balance.period_month,
        "taskChargeAtomic": quote.charge_atomic,
        "workerRewardAtomic": quote.worker_reward_atomic,
        "fibonAtomicPerToken": cached_economy().atomic_units_per_token,
    }
    if _billing_ready(workspace_id):
        return {"status": "ready", **fibonai}
    return {"status": "empty", **fibonai}


def dev_wallets(workspace_id: UUID) -> dict[str, Any]:
    allowance = monthly_allowance_for(workspace_id)
    return {"items": fibon_store().wallets(workspace_id, monthly_allowance=allowance, now=_now())}


def dev_invoices(workspace_id: UUID) -> dict[str, Any]:
    return {"items": fibon_store().invoices(workspace_id), "page": PAGE}


def dev_disputes(workspace_id: UUID) -> dict[str, Any]:
    if workspace_id == DEV_WORKSPACE_PRIMARY:
        items = [
            {"id": "dsp_dev_quality_open", "status": "open"},
            {"id": "dsp_dev_billing_closed", "status": "resolved"},
        ]
    elif workspace_id == DEV_WORKSPACE_STAGING:
        items = [{"id": "dsp_dev_staging_sla", "status": "open"}]
    else:
        items = []
    return {"items": items, "page": PAGE}
