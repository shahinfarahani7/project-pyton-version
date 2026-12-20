"""Connect the consensus engine to dev portal tasks and the dev worker queue.

Nothing here runs unless the consensus policy is enabled and the task type has
a consensus strategy. Sessions live in PostgreSQL because api-gateway creates
them, worker-registry dispatches them, and both must see the same state.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from edgemint.consensus.config import ConsensusConfig, current_config
from edgemint.consensus.engine import ConsensusEngine
from edgemint.consensus.errors import ConsensusError
from edgemint.consensus.event_log import log_event
from edgemint.consensus.records import SessionRecord
from edgemint.consensus.repository import ConsensusRepository, MemoryConsensusRepository
from edgemint.consensus.selection import WorkerCandidate
from edgemint.consensus.states import SessionState

_log = logging.getLogger(__name__)
_lock = threading.Lock()
_engine: ConsensusEngine | None = None
_memory_repository = MemoryConsensusRepository()

S = SessionState


def _event(level: str, code: str, message: str, **fields: Any) -> None:
    log_event(level, "bridge", code, message, **fields)


def _now() -> datetime:
    return datetime.now(tz=UTC)


def consensus_applies(task_type: str) -> bool:
    config = current_config()
    return config.enabled and config.supports(task_type)


def payload_sha256(task_type: str, input_text: str | None, instructions: str | None) -> str:
    body = json.dumps(
        {"taskType": task_type, "input": input_text or "", "instructions": instructions or ""},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def task_payload_sha256(task: dict[str, Any]) -> str:
    return payload_sha256(str(task.get("taskType", "")), task.get("inputText"), task.get("instructions"))


class FixtureCustomerFunds:
    """Release a consensus reservation through the existing FIBON store."""

    def release(self, workspace_id: str, task_id: str) -> bool:
        from edgemint.billing.customer_fibon_store import fibon_store
        from edgemint.dev import fixtures

        workspace = UUID(workspace_id)
        receipt = fibon_store().settle(
            workspace,
            task_id,
            "failed",
            monthly_allowance=fixtures.monthly_allowance_for(workspace),
            now=_now(),
        )
        if receipt is None or receipt.status != "released":
            return False
        row = fixtures.created_task_row(task_id)
        if row is not None:
            row["fibonaiSettlement"] = "refunded"
        return True


def _repository() -> ConsensusRepository:
    from edgemint.building_blocks.sync_database import sync_database_configured

    if sync_database_configured():
        from edgemint.consensus.sql_repository import SqlConsensusRepository

        return SqlConsensusRepository()
    return _memory_repository


def engine() -> ConsensusEngine:
    global _engine
    with _lock:
        if _engine is None:
            _engine = ConsensusEngine(
                _repository(),
                config_provider=current_config,
                funds=FixtureCustomerFunds(),
            )
        return _engine


def use_engine_for_tests(replacement: ConsensusEngine | None) -> None:
    global _engine
    with _lock:
        _engine = replacement


def _require_shared_store(active: ConsensusEngine) -> None:
    from edgemint.building_blocks.settings import get_settings

    if not active.repository.shared_across_processes and get_settings().environment != "test":
        raise ConsensusError("CONSENSUS_REQUIRES_DATABASE")


def open_for_task(task: dict[str, Any], workspace_id: UUID) -> SessionRecord:
    """Open a session for a task whose 40 FIBON reservation already succeeded."""
    active = engine()
    task_id = str(task.get("id"))
    try:
        _require_shared_store(active)
        now = _now()
        session = active.open_session(
            task_id=task_id,
            workspace_id=str(workspace_id),
            task_type=str(task["taskType"]),
            payload_sha256=task_payload_sha256(task),
            now=now,
        )
        reserved = active.mark_funds_reserved(session.session_id, now)
    except Exception as exc:
        _event(
            "error",
            "bridge.open_failed",
            "could not open a consensus session for the task",
            outcome="failure",
            task_id=task_id,
            error_code=exc.args[0] if isinstance(exc, ConsensusError) and exc.args else type(exc).__name__,
            exc=exc,
        )
        raise
    _event(
        "info",
        "bridge.session_opened",
        "session opened and funds marked reserved",
        outcome="success",
        task_id=task_id,
        session_id=reserved.session_id,
        workspaceId=str(workspace_id),
    )
    return reserved


def consensus_quote(config: ConsensusConfig | None = None) -> Any:
    from edgemint.economy.fibonai_token import AcceptedTaskQuote

    active = config or current_config()
    full_workers = 3 * active.worker_reward_atomic
    return AcceptedTaskQuote(1, active.task_cost_atomic, full_workers, active.task_cost_atomic - full_workers)


# Worker-registry side


def online_candidates() -> list[WorkerCandidate]:
    """Phones polling right now, joined with their server-side owner, status and trust."""
    from edgemint.building_blocks.sync_database import sync_database_configured, sync_transaction
    from edgemint.dev import worker_assignments

    seen = worker_assignments.online_devices_seen()
    if not sync_database_configured():
        _event(
            "warn",
            "bridge.candidates_no_database",
            "no shared database; no worker can be selected",
            throttle_seconds=300,
        )
        return []
    if not seen:
        _event("warn", "bridge.candidates_none_online", "no phone has polled recently", onlineDevices=0, throttle_seconds=60)
        return []
    from sqlalchemy import text

    with sync_transaction() as connection:
        rows = connection.execute(
            text(
                """
                SELECT d.public_id, d.account_principal_id, d.status AS device_status,
                       w.status AS worker_status, w.trust_bps
                FROM public.worker_devices d
                JOIN public.workers w ON w.id = d.worker_id
                WHERE d.public_id = ANY(:ids)
                """
            ),
            {"ids": sorted(seen)},
        ).all()
    unknown = sorted(set(seen) - {str(row.public_id) for row in rows})
    if unknown:
        _event(
            "warn",
            "bridge.candidates_unknown_devices",
            "polling devices that are not registered worker devices",
            devices=unknown,
        )
    candidates = []
    for row in rows:
        status = str(row.worker_status)
        if str(row.device_status).lower() in {"banned", "quarantined", "suspended", "revoked"}:
            status = str(row.device_status)
        candidates.append(
            WorkerCandidate(
                device_public_id=str(row.public_id),
                owner_principal_id=str(row.account_principal_id) if row.account_principal_id else None,
                worker_status=status,
                trust_bps=int(row.trust_bps),
                last_seen_at=seen.get(str(row.public_id)),
                # A phone only polls while it is available and its model is ready.
                available=True,
                model_ready=True,
            )
        )
    return candidates


def dispatch(session_id: str) -> dict[str, Any]:
    from edgemint.dev import worker_assignments

    active = engine()
    now = _now()
    session = active.repository.session(session_id)
    if session is None:
        _event(
            "error",
            "bridge.dispatch_unknown_session",
            "dispatch requested for an unknown session",
            outcome="failure",
            session_id=session_id,
            error_code="CONSENSUS_SESSION_UNKNOWN",
        )
        raise ConsensusError("CONSENSUS_SESSION_UNKNOWN")
    if session.state == S.AWAITING_ELIGIBLE_WORKERS and now >= session.selection_deadline_at:
        expired = active.expire_selection(session_id, now)
        return {"status": expired.state.value}
    assignments = active.try_dispatch(session_id, online_candidates(), now)
    if not assignments:
        current = active.repository.session(session_id)
        return {"status": current.state.value if current else "unknown"}
    for item in assignments:
        try:
            worker_assignments.enqueue_consensus_assignment(
                assignment_id=item.assignment_id,
                task_id=session.task_id,
                task_type=session.task_type,
                device_public_id=item.device_public_id,
                payload_sha256=session.payload_sha256,
            )
        except Exception as exc:
            _event(
                "error",
                "bridge.enqueue_failed",
                "assignment persisted but could not be queued; the recovery sweep will retry",
                outcome="failure",
                session_id=session_id,
                task_id=session.task_id,
                assignment_id=item.assignment_id,
                slot=item.slot,
                device_public_id=item.device_public_id,
                exc=exc,
            )
            raise
        _event(
            "info",
            "bridge.enqueued",
            "slot queued for its pinned phone",
            outcome="success",
            session_id=session_id,
            task_id=session.task_id,
            assignment_id=item.assignment_id,
            slot=item.slot,
            device_public_id=item.device_public_id,
        )
    return {"status": "dispatched"}


def dispatch_waiting_sessions() -> list[str]:
    """Retry selection for sessions still short of three independent workers."""
    if not current_config().enabled:
        return []
    active = engine()
    changed = []
    for session in active.repository.sessions_in_states(frozenset({S.AWAITING_ELIGIBLE_WORKERS})):
        try:
            result = dispatch(session.session_id)
        except Exception as exc:
            _log.exception("consensus dispatch retry failed session_id=%s", session.session_id)
            _event(
                "error",
                "bridge.dispatch_retry_failed",
                "selection retry failed for a waiting session",
                outcome="failure",
                session_id=session.session_id,
                task_id=session.task_id,
                exc=exc,
            )
            continue
        if result["status"] != S.AWAITING_ELIGIBLE_WORKERS.value:
            changed.append(session.session_id)
    return changed


def recover_pinned_assignments() -> list[str]:
    """Re-queue the slots a phone has not answered after the in-memory queue was lost.

    The worker-registry queue lives in memory. After a restart, or after a crash
    between the persisted dispatch and the enqueue, a session can sit in
    ``collecting_responses`` while no phone is offered its slots. This rebuilds the
    queue from the persisted assignments. It never selects a worker, never changes
    the pinned device and never creates an assignment, so a session cannot gain a
    fourth slot. A slot that already has a response (valid, invalid or failure) or a
    passed deadline is skipped, and a slot this process already knows is left alone,
    so the sweep is idempotent. A phone that was still running a slot before the
    restart may receive it again; its second upload is ignored as a duplicate.
    """
    if not current_config().enabled:
        return []
    from edgemint.dev import worker_assignments

    active = engine()
    now = _now()
    recovered: list[str] = []
    skipped = {"answered": 0, "deadline_passed": 0, "already_queued": 0, "rejected": 0}
    sessions = active.repository.sessions_in_states(frozenset({S.COLLECTING_RESPONSES}))
    for session in sessions:
        answered = {item.assignment_id for item in active.repository.responses(session.session_id)}
        for item in active.repository.assignments(session.session_id):
            if item.assignment_id in answered:
                skipped["answered"] += 1
                continue
            if item.deadline_at <= now:
                skipped["deadline_passed"] += 1
                continue
            if worker_assignments.is_consensus_assignment(item.assignment_id):
                skipped["already_queued"] += 1
                continue
            from edgemint.dev.assignment_leases import lease_for

            lease = lease_for(item.assignment_id)
            if lease is not None and lease.state in {"completed", "cancelled", "failed"}:
                skipped["answered"] += 1
                continue
            try:
                worker_assignments.enqueue_consensus_assignment(
                    assignment_id=item.assignment_id,
                    task_id=session.task_id,
                    task_type=session.task_type,
                    device_public_id=item.device_public_id,
                    payload_sha256=session.payload_sha256,
                )
            except ValueError as exc:
                skipped["rejected"] += 1
                log_event(
                    "error",
                    "recovery",
                    "recovery.slot_rejected",
                    "queue refused a persisted slot during recovery",
                    outcome="failure",
                    session_id=session.session_id,
                    task_id=session.task_id,
                    assignment_id=item.assignment_id,
                    slot=item.slot,
                    device_public_id=item.device_public_id,
                    exc=exc,
                )
                continue
            recovered.append(item.assignment_id)
            _log.info(
                "consensus assignment recovered assignment_id=%s session_id=%s",
                item.assignment_id,
                session.session_id,
            )
            log_event(
                "info",
                "recovery",
                "recovery.slot_requeued",
                "persisted slot put back on the queue after the in-memory queue was lost",
                outcome="success",
                session_id=session.session_id,
                task_id=session.task_id,
                assignment_id=item.assignment_id,
                slot=item.slot,
                device_public_id=item.device_public_id,
            )
    if recovered:
        log_event(
            "warn",
            "recovery",
            "recovery.pinned_assignments",
            f"{len(recovered)} slot(s) re-queued",
            outcome="success",
            sessionsScanned=len(sessions),
            requeued=len(recovered),
            skipped=skipped,
        )
    return recovered


# API-gateway side


def record_output(
    *,
    assignment_id: str,
    device_public_id: str,
    result_text: str | None,
    structured_json: str | None,
    error_code: str | None = None,
) -> tuple[str, str]:
    """Store one response. Evaluation runs afterwards through ``advance_and_apply``."""
    from edgemint.dev import fixtures

    active = engine()
    assignment = active.repository.assignment(assignment_id)
    if assignment is None:
        _event(
            "error",
            "bridge.upload_unknown_assignment",
            "upload for an assignment that is not in any session",
            outcome="failure",
            assignment_id=assignment_id,
            device_public_id=device_public_id,
            error_code="CONSENSUS_ASSIGNMENT_UNKNOWN",
        )
        raise ConsensusError("CONSENSUS_ASSIGNMENT_UNKNOWN")
    session = active.repository.session(assignment.session_id)
    if session is None:
        _event(
            "error",
            "bridge.upload_unknown_session",
            "assignment without a session",
            outcome="failure",
            assignment_id=assignment_id,
            error_code="CONSENSUS_SESSION_UNKNOWN",
        )
        raise ConsensusError("CONSENSUS_SESSION_UNKNOWN")
    row = fixtures.created_task_row(session.task_id)
    current_hash = task_payload_sha256(row) if row is not None else None
    if row is None:
        _event(
            "warn",
            "bridge.upload_task_row_missing",
            "portal task row not found; payload hash cannot be re-checked",
            session_id=session.session_id,
            task_id=session.task_id,
            assignment_id=assignment_id,
            slot=assignment.slot,
        )
    elif current_hash != session.payload_sha256:
        _event(
            "error",
            "bridge.payload_changed",
            "the task payload differs from the one the session was opened with",
            outcome="failure",
            session_id=session.session_id,
            task_id=session.task_id,
            assignment_id=assignment_id,
            slot=assignment.slot,
            error_code="CONSENSUS_PAYLOAD_CHANGED",
            expectedSha256=session.payload_sha256,
            currentSha256=current_hash,
        )
    result = active.record_response(
        assignment_id=assignment_id,
        device_public_id=device_public_id,
        now=_now(),
        result_text=result_text,
        structured_json=structured_json,
        error_code=error_code,
        current_payload_sha256=current_hash,
    )
    return result.status, session.session_id


def advance_and_apply(session_id: str) -> SessionRecord:
    active = engine()
    try:
        session = active.advance(session_id, _now())
    except Exception as exc:
        _event(
            "error",
            "bridge.advance_failed",
            "advancing the session raised",
            outcome="failure",
            session_id=session_id,
            exc=exc,
        )
        raise
    apply_outcome(session)
    return session


def _selected_text(active: ConsensusEngine, session: SessionRecord) -> str | None:
    decision = active.repository.decision(session.session_id)
    if decision is None or decision.selected_assignment_id is None:
        return None
    for response in active.repository.responses(session.session_id):
        if response.assignment_id == decision.selected_assignment_id:
            return response.response_text
    return None


def apply_outcome(session: SessionRecord) -> bool:
    """Show a decided session on its portal task. Running and settled states map the same way."""
    from edgemint.dev import fixtures

    active = engine()
    row = fixtures.created_task_row(session.task_id)
    if row is None:
        _event(
            "warn",
            "bridge.outcome_task_missing",
            "decided session has no portal task row to update",
            session_id=session.session_id,
            task_id=session.task_id,
            state=session.state.value,
        )
        return False
    decision = active.repository.decision(session.session_id)
    row["consensus"] = {
        "sessionId": session.session_id,
        "state": session.state.value,
        "outcome": decision.outcome if decision else None,
        "ambiguous": bool(decision.ambiguous) if decision else False,
        "reasonCode": decision.reason_code if decision else session.reason_code,
    }
    status = str(row.get("lifecycleStatus") or "")
    if status in {"succeeded", "failed", "cancelled", "expired"}:
        return False
    if decision is not None and decision.outcome in {"full_consensus", "majority_consensus"}:
        selected_text = _selected_text(active, session)
        if not selected_text:
            _event(
                "error",
                "bridge.selected_text_missing",
                "consensus reached but the selected response text is empty",
                outcome="failure",
                session_id=session.session_id,
                task_id=session.task_id,
                error_code="CONSENSUS_SELECTED_TEXT_MISSING",
            )
        applied = fixtures.update_dev_task_execution(
            session.task_id,
            lifecycle_status="succeeded",
            execution_status="completed",
            result_text=selected_text or "",
        )
        if applied:
            _event(
                "info",
                "bridge.outcome_applied",
                "consensus result shown on the portal task",
                outcome="success",
                session_id=session.session_id,
                task_id=session.task_id,
                consensusOutcome=decision.outcome,
            )
        return applied
    if decision is not None:
        reason = "AMBIGUOUS_COMPETING_MAJORITIES" if decision.ambiguous else "NO_CONSENSUS"
        _event(
            "warn",
            "bridge.outcome_applied_failed_task",
            "no consensus: portal task marked failed",
            session_id=session.session_id,
            task_id=session.task_id,
            reason=reason,
        )
        return fixtures.update_dev_task_execution(
            session.task_id,
            lifecycle_status="failed",
            execution_status="failed",
            failure_reason_code="NO_CONSENSUS",
            failure_reason=reason,
        )
    terminal = {S.EXECUTION_FAILED, S.FAILED, S.REFUND_PENDING, S.REFUNDED}
    if session.state in terminal and session.reason_code not in {None, "CUSTOMER_CANCELLED"}:
        _event(
            "warn",
            "bridge.outcome_applied_failed_task",
            "session failed: portal task marked failed",
            outcome="failure",
            session_id=session.session_id,
            task_id=session.task_id,
            error_code=str(session.reason_code),
        )
        return fixtures.update_dev_task_execution(
            session.task_id,
            lifecycle_status="failed",
            execution_status="failed",
            failure_reason_code=str(session.reason_code),
            failure_reason=str(session.reason_code),
        )
    return False


def abort_before_dispatch(task_id: str) -> None:
    """Task creation failed after the session opened; the caller releases the reservation."""
    active = engine()
    session = active.repository.session_for_task(task_id)
    if session is not None:
        active.abort_before_dispatch(session.session_id, _now())


def cancel_for_task(task_id: str) -> bool:
    active = engine()
    session = active.repository.session_for_task(task_id)
    if session is None:
        return False
    cancelled = active.cancel(session.session_id, _now())
    _event(
        "info" if cancelled else "warn",
        "bridge.cancel",
        "session cancelled" if cancelled else "session could not be cancelled (already dispatched or finished)",
        session_id=session.session_id,
        task_id=task_id,
        state=session.state.value,
    )
    return cancelled


def sweep() -> list[str]:
    """Resume sessions after a restart or deadline and mirror outcomes onto portal tasks."""
    from edgemint.dev import fixtures

    if not current_config().enabled:
        return []
    active = engine()
    touched = active.recover(_now())
    if touched:
        _event("info", "bridge.sweep_advanced", f"{len(touched)} session(s) advanced by the sweep", sessions=touched[:20])
    for task_id in fixtures.open_consensus_task_ids():
        session = active.repository.session_for_task(task_id)
        if session is not None:
            apply_outcome(session)
    return touched


def metrics_snapshot() -> dict[str, Any]:
    return engine().metrics.snapshot()
