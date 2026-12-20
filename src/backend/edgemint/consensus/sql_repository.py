"""PostgreSQL consensus store (``database/sql/054_fibonai_consensus.sql``).

Each method is one short transaction. State changes lock the session row and
compare the version; database constraints back the three-assignment limit,
owner and device uniqueness, and immutability of decided records.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from edgemint.building_blocks.sync_database import sync_transaction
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
    SettlementLine,
    SettlementPlanRecord,
    TransitionRecord,
)
from edgemint.consensus.repository import validate_assignment_set
from edgemint.consensus.states import SessionState, assert_transition

# SQL text interpolates only these constants and whitelisted column names; values are bound.
_SESSION_COLUMNS = """
  session_id, task_id, workspace_id, task_type, state, version, config_snapshot, config_sha256,
  algorithm_version, payload_sha256, correlation_id, is_reference, reference_task_id,
  created_at_utc, updated_at_utc, selection_deadline_at_utc, response_deadline_at_utc,
  expires_at_utc, evaluation_lease_until_utc, inference_attempts, settlement_attempts,
  reason_code, funds_reserved
"""

_FIELD_COLUMNS = {
    "response_deadline_at": "response_deadline_at_utc",
    "expires_at": "expires_at_utc",
    "evaluation_lease_until": "evaluation_lease_until_utc",
    "inference_attempts": "inference_attempts",
    "settlement_attempts": "settlement_attempts",
    "reason_code": "reason_code",
    "funds_reserved": "funds_reserved",
}


class _DecisionRaceLost(Exception):
    """Another evaluator committed the decision first; this transaction rolls back."""


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def _session(row: Any) -> SessionRecord:
    snapshot = row.config_snapshot if isinstance(row.config_snapshot, dict) else json.loads(row.config_snapshot)
    return SessionRecord(
        session_id=row.session_id,
        task_id=row.task_id,
        workspace_id=str(row.workspace_id),
        task_type=row.task_type,
        state=SessionState(row.state),
        version=row.version,
        config_snapshot=snapshot,
        config_sha256=row.config_sha256,
        algorithm_version=row.algorithm_version,
        payload_sha256=row.payload_sha256,
        correlation_id=row.correlation_id,
        is_reference=row.is_reference,
        reference_task_id=row.reference_task_id,
        created_at=row.created_at_utc,
        updated_at=row.updated_at_utc,
        selection_deadline_at=row.selection_deadline_at_utc,
        response_deadline_at=row.response_deadline_at_utc,
        expires_at=row.expires_at_utc,
        evaluation_lease_until=row.evaluation_lease_until_utc,
        inference_attempts=row.inference_attempts,
        settlement_attempts=row.settlement_attempts,
        reason_code=row.reason_code,
        funds_reserved=row.funds_reserved,
    )


def _load(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


class SqlConsensusRepository:
    shared_across_processes = True

    def create_session(self, session: SessionRecord) -> SessionRecord:
        try:
            with sync_transaction() as connection:
                connection.execute(
                    text(
                        f"""
                        INSERT INTO public.consensus_sessions ({_SESSION_COLUMNS})"""  # noqa: S608
                        """
                        VALUES (
                          :session_id, :task_id, :workspace_id, :task_type, :state, :version,
                          CAST(:config_snapshot AS jsonb), :config_sha256, :algorithm_version,
                          :payload_sha256, :correlation_id, :is_reference, :reference_task_id,
                          :created_at, :updated_at, :selection_deadline_at, :response_deadline_at,
                          :expires_at, :evaluation_lease_until, :inference_attempts,
                          :settlement_attempts, :reason_code, :funds_reserved
                        )
                        """
                    ),
                    {
                        **asdict(session),
                        "state": session.state.value,
                        "config_snapshot": _json(session.config_snapshot),
                    },
                )
                self._insert_transition(connection, session.session_id, None, session.state.value, None, session.created_at)
        except IntegrityError as exc:
            raise ConsensusError("CONSENSUS_SESSION_EXISTS_FOR_TASK") from exc
        return session

    def _select_session(self, connection: Any, where: str, params: dict[str, Any], lock: bool = False) -> Any:
        suffix = " FOR UPDATE" if lock else ""
        return connection.execute(
            text(f"SELECT {_SESSION_COLUMNS} FROM public.consensus_sessions WHERE {where}{suffix}"),  # noqa: S608
            params,
        ).first()

    def session(self, session_id: str) -> SessionRecord | None:
        with sync_transaction() as connection:
            row = self._select_session(connection, "session_id = :id", {"id": session_id})
        return _session(row) if row is not None else None

    def session_for_task(self, task_id: str) -> SessionRecord | None:
        with sync_transaction() as connection:
            row = self._select_session(connection, "task_id = :id", {"id": task_id})
        return _session(row) if row is not None else None

    def sessions_in_states(self, states: frozenset[SessionState]) -> list[SessionRecord]:
        with sync_transaction() as connection:
            rows = connection.execute(
                text(
                    f"SELECT {_SESSION_COLUMNS} FROM public.consensus_sessions "  # noqa: S608
                    "WHERE state = ANY(:states) ORDER BY updated_at_utc LIMIT 500"
                ),
                {"states": [state.value for state in states]},
            ).all()
        return [_session(row) for row in rows]

    def _insert_transition(
        self, connection: Any, session_id: str, from_state: str | None, to_state: str, reason: str | None, now: datetime
    ) -> None:
        connection.execute(
            text(
                """
                INSERT INTO public.consensus_state_transitions
                  (session_id, from_state, to_state, reason_code, event_at_utc)
                VALUES (:session_id, :from_state, :to_state, :reason, :now)
                """
            ),
            {"session_id": session_id, "from_state": from_state, "to_state": to_state, "reason": reason, "now": now},
        )

    def _apply(
        self,
        connection: Any,
        session_id: str,
        expected_version: int,
        now: datetime,
        updates: dict[str, Any],
        to_state: SessionState | None,
        reason_code: str | None,
    ) -> SessionRecord | None:
        row = self._select_session(connection, "session_id = :id", {"id": session_id}, lock=True)
        if row is None or row.version != expected_version:
            return None
        current = _session(row)
        assignments = []
        params: dict[str, Any] = {"id": session_id, "now": now, "version": expected_version}
        for key, value in updates.items():
            column = _FIELD_COLUMNS.get(key)
            if column is None:
                raise ConsensusError("CONSENSUS_IMMUTABLE_FIELD", key)
            assignments.append(f"{column} = :{key}")
            params[key] = value
        if to_state is not None:
            assert_transition(current.state, to_state)
            assignments.append("state = :state")
            params["state"] = to_state.value
            if reason_code is not None:
                assignments.append("reason_code = :reason_code_value")
                params["reason_code_value"] = reason_code
        assignments.extend(["version = version + 1", "updated_at_utc = :now"])
        updated = connection.execute(
            text(
                f"UPDATE public.consensus_sessions SET {', '.join(assignments)} "  # noqa: S608
                f"WHERE session_id = :id AND version = :version RETURNING {_SESSION_COLUMNS}"
            ),
            params,
        ).first()
        if updated is None:
            return None
        if to_state is not None:
            self._insert_transition(connection, session_id, current.state.value, to_state.value, reason_code, now)
        return _session(updated)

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
        with sync_transaction() as connection:
            return self._apply(connection, session_id, expected_version, now, updates or {}, to_state, reason_code)

    def update_fields(
        self, session_id: str, *, expected_version: int, now: datetime, updates: dict[str, Any]
    ) -> SessionRecord | None:
        with sync_transaction() as connection:
            return self._apply(connection, session_id, expected_version, now, updates, None, None)

    def add_assignments(self, session_id: str, assignments: list[AssignmentRecord]) -> None:
        try:
            with sync_transaction() as connection:
                locked = self._select_session(connection, "session_id = :id", {"id": session_id}, lock=True)
                if locked is None:
                    raise ConsensusError("CONSENSUS_SESSION_UNKNOWN")
                validate_assignment_set(self._assignments(connection, session_id), assignments)
                for item in assignments:
                    connection.execute(
                        text(
                            """
                            INSERT INTO public.consensus_assignments (
                              assignment_id, session_id, slot, device_public_id, owner_principal_id,
                              dispatched_at_utc, deadline_at_utc
                            ) VALUES (
                              :assignment_id, :session_id, :slot, :device_public_id, :owner_principal_id,
                              :dispatched_at, :deadline_at
                            )
                            """
                        ),
                        asdict(item),
                    )
        except IntegrityError as exc:
            raise ConsensusError("CONSENSUS_ASSIGNMENT_CONSTRAINT", type(exc.orig).__name__) from exc

    def _assignments(self, connection: Any, session_id: str) -> list[AssignmentRecord]:
        rows = connection.execute(
            text(
                """
                SELECT assignment_id, session_id, slot, device_public_id, owner_principal_id,
                       dispatched_at_utc, deadline_at_utc
                FROM public.consensus_assignments WHERE session_id = :id ORDER BY slot
                """
            ),
            {"id": session_id},
        ).all()
        return [
            AssignmentRecord(r.assignment_id, r.session_id, r.slot, r.device_public_id, str(r.owner_principal_id),
                             r.dispatched_at_utc, r.deadline_at_utc)
            for r in rows
        ]

    def assignments(self, session_id: str) -> list[AssignmentRecord]:
        with sync_transaction() as connection:
            return self._assignments(connection, session_id)

    def assignment(self, assignment_id: str) -> AssignmentRecord | None:
        with sync_transaction() as connection:
            row = connection.execute(
                text(
                    """
                    SELECT assignment_id, session_id, slot, device_public_id, owner_principal_id,
                           dispatched_at_utc, deadline_at_utc
                    FROM public.consensus_assignments WHERE assignment_id = :id
                    """
                ),
                {"id": assignment_id},
            ).first()
        if row is None:
            return None
        return AssignmentRecord(row.assignment_id, row.session_id, row.slot, row.device_public_id,
                                str(row.owner_principal_id), row.dispatched_at_utc, row.deadline_at_utc)

    def insert_response(self, response: ResponseRecord) -> bool:
        with sync_transaction() as connection:
            inserted = connection.execute(
                text(
                    """
                    INSERT INTO public.consensus_responses (
                      assignment_id, session_id, slot, status, response_text, structured_json,
                      response_sha256, received_at_utc, receipt_sequence, validation
                    ) VALUES (
                      :assignment_id, :session_id, :slot, :status, :response_text, :structured_json,
                      :response_sha256, :received_at, :receipt_sequence, CAST(:validation AS jsonb)
                    )
                    ON CONFLICT (assignment_id) DO NOTHING
                    RETURNING assignment_id
                    """
                ),
                {**asdict(response), "validation": _json(response.validation)},
            ).first()
        return inserted is not None

    def responses(self, session_id: str) -> list[ResponseRecord]:
        with sync_transaction() as connection:
            rows = connection.execute(
                text(
                    """
                    SELECT assignment_id, session_id, slot, status, response_text, structured_json,
                           response_sha256, received_at_utc, receipt_sequence, validation
                    FROM public.consensus_responses WHERE session_id = :id ORDER BY slot
                    """
                ),
                {"id": session_id},
            ).all()
        return [
            ResponseRecord(r.assignment_id, r.session_id, r.slot, r.status, r.response_text, r.structured_json,
                           r.response_sha256, r.received_at_utc, r.receipt_sequence, _load(r.validation))
            for r in rows
        ]

    def next_receipt_sequence(self, session_id: str) -> int:
        del session_id
        with sync_transaction() as connection:
            return int(connection.execute(text("SELECT nextval('public.consensus_receipt_seq')")).scalar_one())

    def record_response_event(self, event: ResponseEventRecord) -> None:
        with sync_transaction() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO public.consensus_response_events
                      (session_id, assignment_id, kind, response_sha256, event_at_utc)
                    VALUES (:session_id, :assignment_id, :kind, :response_sha256, :occurred_at)
                    """
                ),
                asdict(event),
            )

    def response_events(self, session_id: str) -> list[ResponseEventRecord]:
        with sync_transaction() as connection:
            rows = connection.execute(
                text(
                    """
                    SELECT session_id, assignment_id, kind, response_sha256, event_at_utc
                    FROM public.consensus_response_events WHERE session_id = :id ORDER BY event_at_utc
                    """
                ),
                {"id": session_id},
            ).all()
        return [ResponseEventRecord(r.session_id, r.assignment_id, r.kind, r.response_sha256, r.event_at_utc) for r in rows]

    def save_pairs(self, session_id: str, pairs: list[PairRecord]) -> None:
        with sync_transaction() as connection:
            for pair in pairs:
                connection.execute(
                    text(
                        """
                        INSERT INTO public.consensus_pair_evaluations (session_id, pair, evaluation)
                        VALUES (:session_id, :pair, CAST(:evaluation AS jsonb))
                        ON CONFLICT (session_id, pair) DO UPDATE SET evaluation = EXCLUDED.evaluation
                        """
                    ),
                    {"session_id": session_id, "pair": pair.pair, "evaluation": _json(pair.evaluation)},
                )

    def pairs(self, session_id: str) -> list[PairRecord]:
        with sync_transaction() as connection:
            rows = connection.execute(
                text(
                    "SELECT session_id, pair, evaluation FROM public.consensus_pair_evaluations "
                    "WHERE session_id = :id ORDER BY pair"
                ),
                {"id": session_id},
            ).all()
        return [PairRecord(r.session_id, r.pair, _load(r.evaluation)) for r in rows]

    def finalize_decision(
        self,
        decision: DecisionRecord,
        *,
        expected_version: int,
        to_state: SessionState,
        now: datetime,
    ) -> SessionRecord | None:
        try:
            return self._finalize(decision, expected_version=expected_version, to_state=to_state, now=now)
        except _DecisionRaceLost:
            return None

    def _finalize(
        self,
        decision: DecisionRecord,
        *,
        expected_version: int,
        to_state: SessionState,
        now: datetime,
    ) -> SessionRecord | None:
        with sync_transaction() as connection:
            changed = self._apply(
                connection, decision.session_id, expected_version, now, {}, to_state, decision.reason_code
            )
            if changed is None:
                return None
            inserted = connection.execute(
                text(
                    """
                    INSERT INTO public.consensus_decisions (
                      session_id, outcome, ambiguous, members, selected_slot, selected_assignment_id,
                      selected_response_sha256, reason_code, algorithm_version, config_sha256,
                      model_versions, pair_summary, validation_summary, decided_at_utc
                    ) VALUES (
                      :session_id, :outcome, :ambiguous, CAST(:members AS jsonb), :selected_slot,
                      :selected_assignment_id, :selected_response_sha256, :reason_code, :algorithm_version,
                      :config_sha256, CAST(:model_versions AS jsonb), CAST(:pair_summary AS jsonb),
                      CAST(:validation_summary AS jsonb), :decided_at
                    )
                    ON CONFLICT (session_id) DO NOTHING
                    RETURNING session_id
                    """
                ),
                {
                    **asdict(decision),
                    "members": _json(list(decision.members)),
                    "model_versions": _json(decision.model_versions),
                    "pair_summary": _json(decision.pair_summary),
                    "validation_summary": _json(decision.validation_summary),
                },
            ).first()
            if inserted is None:
                raise _DecisionRaceLost
            return changed

    def decision(self, session_id: str) -> DecisionRecord | None:
        with sync_transaction() as connection:
            r = connection.execute(
                text(
                    """
                    SELECT session_id, outcome, ambiguous, members, selected_slot, selected_assignment_id,
                           selected_response_sha256, reason_code, algorithm_version, config_sha256,
                           model_versions, pair_summary, validation_summary, decided_at_utc
                    FROM public.consensus_decisions WHERE session_id = :id
                    """
                ),
                {"id": session_id},
            ).first()
        if r is None:
            return None
        return DecisionRecord(
            r.session_id, r.outcome, r.ambiguous, tuple(_load(r.members)), r.selected_slot, r.selected_assignment_id,
            r.selected_response_sha256, r.reason_code, r.algorithm_version, r.config_sha256,
            _load(r.model_versions), _load(r.pair_summary), _load(r.validation_summary), r.decided_at_utc,
        )

    def save_plan(self, plan: SettlementPlanRecord) -> SettlementPlanRecord:
        with sync_transaction() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO public.consensus_settlement_plans (
                      settlement_id, session_id, task_id, workspace_id, outcome, policy, reserved_atomic,
                      lines, customer_release_atomic, held_atomic, plan_sha256, created_at_utc
                    ) VALUES (
                      :settlement_id, :session_id, :task_id, :workspace_id, :outcome, :policy, :reserved_atomic,
                      CAST(:lines AS jsonb), :customer_release_atomic, :held_atomic, :plan_sha256, :created_at
                    )
                    ON CONFLICT (session_id) DO NOTHING
                    """
                ),
                {**asdict(plan), "lines": _json([asdict(line) for line in plan.lines])},
            )
        stored = self.plan(plan.session_id)
        if stored is None:
            raise ConsensusError("SETTLEMENT_PLAN_MISSING")
        return stored

    def plan(self, session_id: str) -> SettlementPlanRecord | None:
        with sync_transaction() as connection:
            r = connection.execute(
                text(
                    """
                    SELECT settlement_id, session_id, task_id, workspace_id, outcome, policy, reserved_atomic,
                           lines, customer_release_atomic, held_atomic, plan_sha256, created_at_utc
                    FROM public.consensus_settlement_plans WHERE session_id = :id
                    """
                ),
                {"id": session_id},
            ).first()
        if r is None:
            return None
        lines = tuple(SettlementLine(**item) for item in _load(r.lines))
        return SettlementPlanRecord(
            r.settlement_id, r.session_id, r.task_id, str(r.workspace_id), r.outcome, r.policy, r.reserved_atomic,
            lines, r.customer_release_atomic, r.held_atomic, r.plan_sha256, r.created_at_utc,
        )

    def record_settlement_attempt(self, attempt: SettlementAttemptRecord) -> bool:
        with sync_transaction() as connection:
            inserted = connection.execute(
                text(
                    """
                    INSERT INTO public.consensus_settlement_attempts (
                      settlement_id, attempt, idempotency_key, executor, status, detail,
                      external_reference, event_at_utc
                    ) VALUES (
                      :settlement_id, :attempt, :idempotency_key, :executor, :status, :detail,
                      :external_reference, :occurred_at
                    )
                    ON CONFLICT (settlement_id, attempt) DO NOTHING
                    RETURNING id
                    """
                ),
                asdict(attempt),
            ).first()
        return inserted is not None

    def settlement_attempts(self, settlement_id: str) -> list[SettlementAttemptRecord]:
        with sync_transaction() as connection:
            rows = connection.execute(
                text(
                    """
                    SELECT settlement_id, attempt, idempotency_key, executor, status, detail,
                           external_reference, event_at_utc
                    FROM public.consensus_settlement_attempts WHERE settlement_id = :id ORDER BY attempt
                    """
                ),
                {"id": settlement_id},
            ).all()
        return [
            SettlementAttemptRecord(r.settlement_id, r.attempt, r.idempotency_key, r.executor, r.status, r.detail,
                                    r.external_reference, r.event_at_utc)
            for r in rows
        ]

    def add_reputation_event(self, event: ReputationEventRecord) -> None:
        with sync_transaction() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO public.consensus_reputation_events (
                      session_id, device_public_id, owner_principal_id, kind, is_reference, detail, event_at_utc
                    ) VALUES (
                      :session_id, :device_public_id, :owner_principal_id, :kind, :is_reference,
                      CAST(:detail AS jsonb), :occurred_at
                    )
                    """
                ),
                {**asdict(event), "detail": _json(event.detail)},
            )

    def reputation_events(self, session_id: str) -> list[ReputationEventRecord]:
        with sync_transaction() as connection:
            rows = connection.execute(
                text(
                    """
                    SELECT session_id, device_public_id, owner_principal_id, kind, is_reference, detail, event_at_utc
                    FROM public.consensus_reputation_events WHERE session_id = :id ORDER BY event_at_utc
                    """
                ),
                {"id": session_id},
            ).all()
        return [
            ReputationEventRecord(r.session_id, r.device_public_id,
                                  str(r.owner_principal_id) if r.owner_principal_id else None,
                                  r.kind, r.is_reference, _load(r.detail), r.event_at_utc)
            for r in rows
        ]

    def transitions(self, session_id: str) -> list[TransitionRecord]:
        with sync_transaction() as connection:
            rows = connection.execute(
                text(
                    """
                    SELECT session_id, from_state, to_state, reason_code, event_at_utc
                    FROM public.consensus_state_transitions WHERE session_id = :id ORDER BY event_at_utc, id
                    """
                ),
                {"id": session_id},
            ).all()
        return [TransitionRecord(r.session_id, r.from_state, r.to_state, r.reason_code, r.event_at_utc) for r in rows]
