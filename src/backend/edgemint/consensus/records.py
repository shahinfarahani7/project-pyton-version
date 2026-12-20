"""Persisted consensus records. Field names mirror ``database/sql/054_fibonai_consensus.sql``."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from edgemint.consensus.states import SessionState


@dataclass(frozen=True, slots=True)
class SessionRecord:
    session_id: str
    task_id: str
    workspace_id: str
    task_type: str
    state: SessionState
    version: int
    config_snapshot: dict[str, Any]
    config_sha256: str
    algorithm_version: str
    payload_sha256: str
    correlation_id: str
    is_reference: bool
    reference_task_id: str | None
    created_at: datetime
    updated_at: datetime
    selection_deadline_at: datetime
    response_deadline_at: datetime | None = None
    expires_at: datetime | None = None
    evaluation_lease_until: datetime | None = None
    inference_attempts: int = 0
    settlement_attempts: int = 0
    reason_code: str | None = None
    funds_reserved: bool = False


@dataclass(frozen=True, slots=True)
class AssignmentRecord:
    assignment_id: str
    session_id: str
    slot: str
    device_public_id: str
    owner_principal_id: str
    dispatched_at: datetime
    deadline_at: datetime


@dataclass(frozen=True, slots=True)
class ResponseRecord:
    assignment_id: str
    session_id: str
    slot: str
    status: str
    response_text: str | None
    structured_json: str | None
    response_sha256: str | None
    received_at: datetime
    receipt_sequence: int
    validation: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ResponseEventRecord:
    session_id: str
    assignment_id: str
    kind: str
    response_sha256: str | None
    occurred_at: datetime


@dataclass(frozen=True, slots=True)
class PairRecord:
    session_id: str
    pair: str
    evaluation: dict[str, Any]


@dataclass(frozen=True, slots=True)
class DecisionRecord:
    session_id: str
    outcome: str
    ambiguous: bool
    members: tuple[str, ...]
    selected_slot: str | None
    selected_assignment_id: str | None
    selected_response_sha256: str | None
    reason_code: str
    algorithm_version: str
    config_sha256: str
    model_versions: dict[str, Any]
    pair_summary: dict[str, Any]
    validation_summary: dict[str, Any]
    decided_at: datetime


@dataclass(frozen=True, slots=True)
class SettlementLine:
    kind: str
    recipient_id: str
    amount_atomic: int
    slot: str | None = None
    device_public_id: str | None = None


@dataclass(frozen=True, slots=True)
class SettlementPlanRecord:
    settlement_id: str
    session_id: str
    task_id: str
    workspace_id: str
    outcome: str
    policy: str
    reserved_atomic: int
    lines: tuple[SettlementLine, ...]
    customer_release_atomic: int
    held_atomic: int
    plan_sha256: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class SettlementAttemptRecord:
    settlement_id: str
    attempt: int
    idempotency_key: str
    executor: str
    status: str
    detail: str | None
    external_reference: str | None
    occurred_at: datetime


@dataclass(frozen=True, slots=True)
class TransitionRecord:
    session_id: str
    from_state: str | None
    to_state: str
    reason_code: str | None
    occurred_at: datetime


@dataclass(frozen=True, slots=True)
class ReputationEventRecord:
    session_id: str
    device_public_id: str
    owner_principal_id: str | None
    kind: str
    is_reference: bool
    detail: dict[str, Any]
    occurred_at: datetime
