"""Consensus persistence contract and the in-process implementation.

The in-memory repository enforces the same uniqueness and immutability rules as
the PostgreSQL schema: one session per task, at most three assignments with
distinct slots, devices and owners, one response per assignment, one decision
and one settlement plan per session, and compare-and-swap state changes.
"""

from __future__ import annotations

import threading
from dataclasses import replace
from datetime import datetime
from typing import Any, Protocol

from edgemint.consensus.config import FIXED_WORKER_COUNT, SLOTS
from edgemint.consensus.errors import ConsensusError
from edgemint.consensus.records import (
    AssignmentRecord,
    DecisionRecord,
    PairRecord,
    ReputationEventRecord,
    ResponseEventRecord,
    ResponseRecord,
    SessionRecord,
    SettlementAttemptRecord,
    SettlementPlanRecord,
    TransitionRecord,
)
from edgemint.consensus.states import SessionState, assert_transition


class ConsensusRepository(Protocol):
    shared_across_processes: bool

    def create_session(self, session: SessionRecord) -> SessionRecord: ...

    def session(self, session_id: str) -> SessionRecord | None: ...

    def session_for_task(self, task_id: str) -> SessionRecord | None: ...

    def sessions_in_states(self, states: frozenset[SessionState]) -> list[SessionRecord]: ...

    def transition(
        self,
        session_id: str,
        *,
        expected_version: int,
        to_state: SessionState,
        reason_code: str | None,
        now: datetime,
        updates: dict[str, Any] | None = None,
    ) -> SessionRecord | None: ...

    def update_fields(
        self, session_id: str, *, expected_version: int, now: datetime, updates: dict[str, Any]
    ) -> SessionRecord | None: ...

    def add_assignments(self, session_id: str, assignments: list[AssignmentRecord]) -> None: ...

    def assignments(self, session_id: str) -> list[AssignmentRecord]: ...

    def assignment(self, assignment_id: str) -> AssignmentRecord | None: ...

    def insert_response(self, response: ResponseRecord) -> bool: ...

    def responses(self, session_id: str) -> list[ResponseRecord]: ...

    def next_receipt_sequence(self, session_id: str) -> int: ...

    def record_response_event(self, event: ResponseEventRecord) -> None: ...

    def response_events(self, session_id: str) -> list[ResponseEventRecord]: ...

    def save_pairs(self, session_id: str, pairs: list[PairRecord]) -> None: ...

    def pairs(self, session_id: str) -> list[PairRecord]: ...

    def finalize_decision(
        self,
        decision: DecisionRecord,
        *,
        expected_version: int,
        to_state: SessionState,
        now: datetime,
    ) -> SessionRecord | None: ...

    def decision(self, session_id: str) -> DecisionRecord | None: ...

    def save_plan(self, plan: SettlementPlanRecord) -> SettlementPlanRecord: ...

    def plan(self, session_id: str) -> SettlementPlanRecord | None: ...

    def record_settlement_attempt(self, attempt: SettlementAttemptRecord) -> bool: ...

    def settlement_attempts(self, settlement_id: str) -> list[SettlementAttemptRecord]: ...

    def add_reputation_event(self, event: ReputationEventRecord) -> None: ...

    def reputation_events(self, session_id: str) -> list[ReputationEventRecord]: ...

    def transitions(self, session_id: str) -> list[TransitionRecord]: ...


def validate_assignment_set(existing: list[AssignmentRecord], new: list[AssignmentRecord]) -> None:
    combined = [*existing, *new]
    if len(combined) > FIXED_WORKER_COUNT:
        raise ConsensusError("CONSENSUS_MAXIMUM_THREE_ASSIGNMENTS")
    slots = [item.slot for item in combined]
    if any(slot not in SLOTS for slot in slots) or len(set(slots)) != len(slots):
        raise ConsensusError("CONSENSUS_ASSIGNMENT_SLOT_CONFLICT")
    devices = [item.device_public_id for item in combined]
    if len(set(devices)) != len(devices):
        raise ConsensusError("CONSENSUS_DUPLICATE_DEVICE")
    owners = [item.owner_principal_id for item in combined]
    if any(not owner for owner in owners) or len(set(owners)) != len(owners):
        raise ConsensusError("CONSENSUS_DUPLICATE_OWNER")


class MemoryConsensusRepository:
    """Single-process store for tests and local runs; not shared across services."""

    shared_across_processes = False

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sessions: dict[str, SessionRecord] = {}
        self._by_task: dict[str, str] = {}
        self._assignments: dict[str, list[AssignmentRecord]] = {}
        self._assignment_index: dict[str, AssignmentRecord] = {}
        self._responses: dict[str, ResponseRecord] = {}
        self._receipts: dict[str, int] = {}
        self._events: list[ResponseEventRecord] = []
        self._pairs: dict[tuple[str, str], PairRecord] = {}
        self._decisions: dict[str, DecisionRecord] = {}
        self._plans: dict[str, SettlementPlanRecord] = {}
        self._attempts: dict[str, list[SettlementAttemptRecord]] = {}
        self._idempotency: set[str] = set()
        self._reputation: list[ReputationEventRecord] = []
        self._transitions: list[TransitionRecord] = []

    def create_session(self, session: SessionRecord) -> SessionRecord:
        with self._lock:
            if session.task_id in self._by_task:
                raise ConsensusError("CONSENSUS_SESSION_EXISTS_FOR_TASK")
            if session.session_id in self._sessions:
                raise ConsensusError("CONSENSUS_SESSION_EXISTS")
            self._sessions[session.session_id] = session
            self._by_task[session.task_id] = session.session_id
            self._transitions.append(
                TransitionRecord(session.session_id, None, session.state.value, None, session.created_at)
            )
            return session

    def session(self, session_id: str) -> SessionRecord | None:
        with self._lock:
            return self._sessions.get(session_id)

    def session_for_task(self, task_id: str) -> SessionRecord | None:
        with self._lock:
            session_id = self._by_task.get(task_id)
            return self._sessions.get(session_id) if session_id else None

    def sessions_in_states(self, states: frozenset[SessionState]) -> list[SessionRecord]:
        with self._lock:
            return [session for session in self._sessions.values() if session.state in states]

    def transition(
        self,
        session_id: str,
        *,
        expected_version: int,
        to_state: SessionState,
        reason_code: str | None,
        now: datetime,
        updates: dict[str, Any] | None = None,
    ) -> SessionRecord | None:
        with self._lock:
            current = self._sessions.get(session_id)
            if current is None or current.version != expected_version:
                return None
            assert_transition(current.state, to_state)
            changed = replace(
                current,
                **(updates or {}),
                state=to_state,
                version=current.version + 1,
                updated_at=now,
                reason_code=reason_code if reason_code is not None else current.reason_code,
            )
            self._sessions[session_id] = changed
            self._transitions.append(
                TransitionRecord(session_id, current.state.value, to_state.value, reason_code, now)
            )
            return changed

    def update_fields(
        self, session_id: str, *, expected_version: int, now: datetime, updates: dict[str, Any]
    ) -> SessionRecord | None:
        forbidden = {"state", "version", "session_id", "task_id", "config_snapshot", "config_sha256"}
        if forbidden & set(updates):
            raise ConsensusError("CONSENSUS_IMMUTABLE_FIELD")
        with self._lock:
            current = self._sessions.get(session_id)
            if current is None or current.version != expected_version:
                return None
            changed = replace(current, **updates, version=current.version + 1, updated_at=now)
            self._sessions[session_id] = changed
            return changed

    def add_assignments(self, session_id: str, assignments: list[AssignmentRecord]) -> None:
        with self._lock:
            if session_id not in self._sessions:
                raise ConsensusError("CONSENSUS_SESSION_UNKNOWN")
            if any(item.session_id != session_id for item in assignments):
                raise ConsensusError("CONSENSUS_ASSIGNMENT_SESSION_MISMATCH")
            existing = self._assignments.get(session_id, [])
            validate_assignment_set(existing, assignments)
            if any(item.assignment_id in self._assignment_index for item in assignments):
                raise ConsensusError("CONSENSUS_ASSIGNMENT_EXISTS")
            self._assignments[session_id] = [*existing, *assignments]
            for item in assignments:
                self._assignment_index[item.assignment_id] = item

    def assignments(self, session_id: str) -> list[AssignmentRecord]:
        with self._lock:
            return sorted(self._assignments.get(session_id, []), key=lambda item: item.slot)

    def assignment(self, assignment_id: str) -> AssignmentRecord | None:
        with self._lock:
            return self._assignment_index.get(assignment_id)

    def insert_response(self, response: ResponseRecord) -> bool:
        with self._lock:
            if response.assignment_id in self._responses:
                return False
            self._responses[response.assignment_id] = response
            return True

    def responses(self, session_id: str) -> list[ResponseRecord]:
        with self._lock:
            return sorted(
                (item for item in self._responses.values() if item.session_id == session_id),
                key=lambda item: item.slot,
            )

    def next_receipt_sequence(self, session_id: str) -> int:
        with self._lock:
            value = self._receipts.get(session_id, 0) + 1
            self._receipts[session_id] = value
            return value

    def record_response_event(self, event: ResponseEventRecord) -> None:
        with self._lock:
            self._events.append(event)

    def response_events(self, session_id: str) -> list[ResponseEventRecord]:
        with self._lock:
            return [event for event in self._events if event.session_id == session_id]

    def save_pairs(self, session_id: str, pairs: list[PairRecord]) -> None:
        with self._lock:
            if session_id in self._decisions:
                raise ConsensusError("CONSENSUS_DECISION_IMMUTABLE")
            for pair in pairs:
                self._pairs[(session_id, pair.pair)] = pair

    def pairs(self, session_id: str) -> list[PairRecord]:
        with self._lock:
            return sorted(
                (pair for (sid, _), pair in self._pairs.items() if sid == session_id),
                key=lambda pair: pair.pair,
            )

    def finalize_decision(
        self,
        decision: DecisionRecord,
        *,
        expected_version: int,
        to_state: SessionState,
        now: datetime,
    ) -> SessionRecord | None:
        with self._lock:
            if decision.session_id in self._decisions:
                return None
            current = self._sessions.get(decision.session_id)
            if current is None or current.version != expected_version:
                return None
            changed = self.transition(
                decision.session_id,
                expected_version=expected_version,
                to_state=to_state,
                reason_code=decision.reason_code,
                now=now,
            )
            if changed is None:
                return None
            self._decisions[decision.session_id] = decision
            return changed

    def decision(self, session_id: str) -> DecisionRecord | None:
        with self._lock:
            return self._decisions.get(session_id)

    def save_plan(self, plan: SettlementPlanRecord) -> SettlementPlanRecord:
        with self._lock:
            existing = self._plans.get(plan.session_id)
            if existing is not None:
                return existing
            self._plans[plan.session_id] = plan
            return plan

    def plan(self, session_id: str) -> SettlementPlanRecord | None:
        with self._lock:
            return self._plans.get(session_id)

    def record_settlement_attempt(self, attempt: SettlementAttemptRecord) -> bool:
        with self._lock:
            key = f"{attempt.idempotency_key}:{attempt.attempt}"
            if key in self._idempotency:
                return False
            self._idempotency.add(key)
            self._attempts.setdefault(attempt.settlement_id, []).append(attempt)
            return True

    def settlement_attempts(self, settlement_id: str) -> list[SettlementAttemptRecord]:
        with self._lock:
            return list(self._attempts.get(settlement_id, []))

    def add_reputation_event(self, event: ReputationEventRecord) -> None:
        with self._lock:
            self._reputation.append(event)

    def reputation_events(self, session_id: str) -> list[ReputationEventRecord]:
        with self._lock:
            return [event for event in self._reputation if event.session_id == session_id]

    def transitions(self, session_id: str) -> list[TransitionRecord]:
        with self._lock:
            return [item for item in self._transitions if item.session_id == session_id]
