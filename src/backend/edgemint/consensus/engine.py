"""Consensus session orchestration.

Every state change is a short compare-and-swap write. The deterministic
comparison runs between writes, never inside a transaction, and uses no model. No path in this module creates a
fourth assignment, a second round or a replacement worker.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from random import Random
from typing import Any, Protocol

from edgemint.consensus.agreement import PairEvaluation, PairwiseResult, evaluate_pairs
from edgemint.consensus.config import (
    ALGORITHM_VERSION,
    SLOTS,
    ConsensusConfig,
    config_from_snapshot,
)
from edgemint.consensus.deterministic_checks import ComparisonRules
from edgemint.consensus.decision import Outcome, decide, select_final_response
from edgemint.consensus.errors import ConsensusError
from edgemint.consensus.event_log import log_event
from edgemint.consensus.metrics import ConsensusMetrics
from edgemint.consensus.metrics import metrics as default_metrics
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
)
from edgemint.consensus.reference_tasks import reference_task
from edgemint.consensus.repository import ConsensusRepository
from edgemint.consensus.similarity import ComparisonUnavailable, LexicalComparator
from edgemint.consensus.selection import WorkerCandidate, eligibility, select_independent_workers
from edgemint.consensus.settlement import (
    IntentOnlyExecutor,
    LedgerPort,
    SettlementAuthorization,
    SettlementExecutor,
    build_plan,
    idempotency_key,
    verify_plan,
)
from edgemint.consensus.states import PRE_DISPATCH_STATES, SessionState
from edgemint.consensus.validation import (
    ComparableResponse,
    ResponseStatus,
    strategy_for,
    validate_response,
)

S = SessionState

# event name -> (level, outcome, stored event code). Unlisted events are info.
_EVENT_LEVELS: dict[str, tuple[str, str, str]] = {
    "session_opened": ("info", "none", "session.opened"),
    "dispatched": ("info", "success", "dispatch.completed"),
    "awaiting_eligible_workers": ("warn", "none", "dispatch.awaiting_eligible_workers"),
    "capacity_failure": ("error", "failure", "dispatch.capacity_failure"),
    "response_recorded": ("info", "success", "response.recorded"),
    "response_late": ("warn", "failure", "response.late"),
    "response_duplicate": ("warn", "failure", "response.duplicate"),
    "response_timeout": ("warn", "failure", "response.timeout"),
    "execution_failed": ("error", "failure", "session.execution_failed"),
    "evaluation_unavailable": ("warn", "failure", "evaluation.unavailable"),
    "evaluation_failed_terminal": ("error", "failure", "evaluation.failed_terminal"),
    "pair_evaluated": ("info", "none", "evaluation.pair"),
    "pair_evaluation_failed": ("error", "failure", "evaluation.pair_failed"),
    "decided": ("info", "success", "decision.made"),
    "decision_no_consensus": ("warn", "none", "decision.no_consensus"),
    "decision_race_lost": ("warn", "none", "decision.race_lost"),
    "settlement_intent": ("info", "success", "settlement.intent_recorded"),
    "funds_release_failed": ("error", "failure", "settlement.funds_release_failed"),
    "settlement_failed": ("error", "failure", "settlement.failed"),
    "cas_conflict": ("warn", "failure", "session.cas_conflict"),
    "state_transition": ("debug", "none", "session.transition"),
    "evaluation_lease_held": ("debug", "none", "evaluation.lease_held"),
    "funds_failed": ("error", "failure", "session.funds_failed"),
    "cancelled": ("info", "none", "session.cancelled"),
    "reference_result": ("info", "none", "reference.result"),
}
ComparatorProvider = Callable[[ConsensusConfig], LexicalComparator]


def comparator_from_config(config: ConsensusConfig) -> LexicalComparator:
    """Build the comparator from the session's frozen parameters. Pure CPU; no network, no model."""
    return LexicalComparator(config.similarity_params())


class CustomerFunds(Protocol):
    def release(self, workspace_id: str, task_id: str) -> bool: ...


@dataclass(frozen=True, slots=True)
class RecordResult:
    status: str
    session_id: str


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def assignment_id_for(task_id: str, slot: str) -> str:
    return f"{task_id}.{slot}"


class ConsensusEngine:
    def __init__(
        self,
        repository: ConsensusRepository,
        *,
        config_provider: Callable[[], ConsensusConfig],
        comparator_provider: ComparatorProvider = comparator_from_config,
        funds: CustomerFunds | None = None,
        metrics: ConsensusMetrics | None = None,
    ) -> None:
        self.repository = repository
        self._config_provider = config_provider
        self._comparator_provider = comparator_provider
        self._funds = funds
        self.metrics = metrics or default_metrics

    # Session creation and funding

    def open_session(
        self,
        *,
        task_id: str,
        workspace_id: str,
        task_type: str,
        payload_sha256: str,
        now: datetime,
        correlation_id: str | None = None,
        reference_task_id: str | None = None,
    ) -> SessionRecord:
        config = self._config_provider()
        if not config.enabled:
            raise ConsensusError("CONSENSUS_DISABLED")
        strategy_for(task_type, config.task_type_strategies)
        if reference_task_id is not None:
            if not config.enable_reference_tasks:
                raise ConsensusError("CONSENSUS_REFERENCE_TASKS_DISABLED")
            reference = reference_task(reference_task_id)
            if reference.task_type != task_type:
                raise ConsensusError("REFERENCE_TASK_TYPE_MISMATCH")
        if len(payload_sha256) != 64:
            raise ConsensusError("CONSENSUS_PAYLOAD_HASH_INVALID")
        snapshot = config.snapshot()
        session = SessionRecord(
            session_id=f"cns_{secrets.token_hex(12)}",
            task_id=task_id,
            workspace_id=workspace_id,
            task_type=task_type,
            state=S.CREATED,
            version=1,
            config_snapshot=snapshot,
            config_sha256=config.snapshot_sha256(),
            algorithm_version=ALGORITHM_VERSION,
            payload_sha256=payload_sha256,
            correlation_id=correlation_id or f"cor_{secrets.token_hex(8)}",
            is_reference=reference_task_id is not None,
            reference_task_id=reference_task_id,
            created_at=now,
            updated_at=now,
            selection_deadline_at=now + timedelta(seconds=config.selection_seconds),
            expires_at=now + timedelta(seconds=config.session_expiration_seconds),
        )
        created = self.repository.create_session(session)
        moved = self._transition(created, S.AWAITING_FUNDS_RESERVATION, None, now)
        self.metrics.increment("sessions_opened")
        self._log(
            "session_opened",
            moved,
            taskType=task_type,
            configSha256=session.config_sha256,
            algorithmVersion=ALGORITHM_VERSION,
            similarity=config.similarity_params().descriptor(),
            isReference=session.is_reference,
            message="consensus session opened",
        )
        return moved

    def mark_funds_reserved(self, session_id: str, now: datetime) -> SessionRecord:
        session = self._require(session_id)
        reserved = self._transition(session, S.FUNDS_RESERVED, None, now, updates={"funds_reserved": True})
        return self._transition(reserved, S.AWAITING_ELIGIBLE_WORKERS, None, now)

    def mark_funds_failed(self, session_id: str, reason_code: str, now: datetime) -> SessionRecord:
        """Insufficient balance or reservation error: no dispatch and nothing to settle."""
        session = self._require(session_id)
        failed = self._transition(session, S.FAILED, reason_code, now)
        self._log("funds_failed", failed, error_code=reason_code, message="funds reservation failed; nothing dispatched")
        return failed

    # Worker selection and dispatch

    def try_dispatch(
        self,
        session_id: str,
        candidates: list[WorkerCandidate],
        now: datetime,
        *,
        rng: Random | None = None,
    ) -> list[AssignmentRecord] | None:
        """Select and record exactly three assignments, or none.

        Returns the assignments when this call dispatched them. A concurrent
        caller that loses the compare-and-swap gets None and dispatches nothing.
        """
        session = self._require(session_id)
        if session.state != S.AWAITING_ELIGIBLE_WORKERS:
            return None
        config = config_from_snapshot(session.config_snapshot)
        if now >= session.selection_deadline_at:
            self._capacity_failure(session, now)
            return None
        report = eligibility(candidates, task_type=session.task_type, config=config, now=now)
        chosen = select_independent_workers(report.eligible, rng=rng)
        if chosen is None:
            self._log(
                "awaiting_eligible_workers",
                session,
                eligible=len(report.eligible),
                candidates=len(candidates),
                distinctOwners=len({item.owner_principal_id for item in report.eligible}),
                rejected=report.rejected,
                message="fewer than three eligible independent workers",
                throttle_seconds=60,
            )
            return None
        dispatching = self.repository.transition(
            session.session_id,
            expected_version=session.version,
            to_state=S.DISPATCHING,
            reason_code=None,
            now=now,
        )
        if dispatching is None:
            return None
        deadline = now + timedelta(seconds=config.response_seconds)
        assignments = [
            AssignmentRecord(
                assignment_id=assignment_id_for(session.task_id, slot),
                session_id=session.session_id,
                slot=slot,
                device_public_id=candidate.device_public_id,
                owner_principal_id=str(candidate.owner_principal_id),
                dispatched_at=now,
                deadline_at=deadline,
            )
            for slot, candidate in zip(SLOTS, chosen, strict=True)
        ]
        try:
            self.repository.add_assignments(session.session_id, assignments)
        except ConsensusError as exc:
            self._transition(dispatching, S.EXECUTION_FAILED, "DISPATCH_PERSISTENCE_FAILED", now)
            self._log(
                "execution_failed",
                dispatching,
                error_code="DISPATCH_PERSISTENCE_FAILED",
                detail=str(exc)[:200],
                message="could not persist the three assignments",
            )
            raise
        self._transition(
            dispatching,
            S.COLLECTING_RESPONSES,
            None,
            now,
            updates={"response_deadline_at": deadline},
        )
        self._log(
            "dispatched",
            session,
            slots=list(SLOTS),
            devices={item.slot: item.device_public_id for item in assignments},
            eligible=len(report.eligible),
            responseDeadline=deadline.isoformat(),
            message="three assignments recorded",
        )
        return assignments

    def _capacity_failure(self, session: SessionRecord, now: datetime) -> None:
        failed = self.repository.transition(
            session.session_id,
            expected_version=session.version,
            to_state=S.EXECUTION_FAILED,
            reason_code="CAPACITY_INSUFFICIENT_ELIGIBLE_WORKERS",
            now=now,
        )
        if failed is not None:
            self.metrics.increment("capacity_failures")
            self.metrics.increment("execution_failed")
            self._log(
                "capacity_failure",
                failed,
                error_code="CAPACITY_INSUFFICIENT_ELIGIBLE_WORKERS",
                message="selection deadline passed without three eligible workers",
            )
            self._plan_and_settle(failed, now)

    def expire_selection(self, session_id: str, now: datetime) -> SessionRecord:
        session = self._require(session_id)
        if session.state == S.AWAITING_ELIGIBLE_WORKERS and now >= session.selection_deadline_at:
            self._capacity_failure(session, now)
        return self._require(session_id)

    # Response collection

    def record_response(
        self,
        *,
        assignment_id: str,
        device_public_id: str,
        now: datetime,
        result_text: str | None = None,
        structured_json: str | None = None,
        error_code: str | None = None,
        current_payload_sha256: str | None = None,
    ) -> RecordResult:
        assignment = self.repository.assignment(assignment_id)
        if assignment is None:
            log_event(
                "error",
                "engine",
                "response.assignment_unknown",
                "response for an assignment that is not part of any session",
                outcome="failure",
                assignment_id=assignment_id,
                device_public_id=device_public_id,
                error_code="CONSENSUS_ASSIGNMENT_UNKNOWN",
            )
            raise ConsensusError("CONSENSUS_ASSIGNMENT_UNKNOWN")
        if assignment.device_public_id != device_public_id:
            log_event(
                "error",
                "engine",
                "response.device_mismatch",
                "response from a device that does not own the assignment",
                outcome="failure",
                session_id=assignment.session_id,
                assignment_id=assignment_id,
                slot=assignment.slot,
                device_public_id=device_public_id,
                error_code="CONSENSUS_ASSIGNMENT_DEVICE_MISMATCH",
                expectedDevice=assignment.device_public_id,
            )
            raise ConsensusError("CONSENSUS_ASSIGNMENT_DEVICE_MISMATCH")
        session = self._require(assignment.session_id)
        digest = _sha(result_text) if result_text is not None else None
        late = session.state != S.COLLECTING_RESPONSES or now >= assignment.deadline_at
        if late:
            self._event(
                session,
                assignment_id,
                "late",
                digest,
                now,
                slot=assignment.slot,
                device_public_id=device_public_id,
                sessionState=session.state.value,
                deadline=assignment.deadline_at.isoformat(),
                lateBySeconds=round((now - assignment.deadline_at).total_seconds(), 3),
            )
            self.metrics.increment("responses_late")
            return RecordResult("late", session.session_id)
        config = config_from_snapshot(session.config_snapshot)
        outcome = validate_response(
            task_type=session.task_type,
            task_type_strategies=config.task_type_strategies,
            result_text=result_text,
            structured_json=structured_json,
            error_code=error_code,
            minimum_chars=config.response_minimum_chars,
            maximum_chars=config.response_maximum_chars,
            payload_sha256_expected=session.payload_sha256,
            payload_sha256_current=current_payload_sha256,
        )
        response = ResponseRecord(
            assignment_id=assignment_id,
            session_id=session.session_id,
            slot=assignment.slot,
            status=outcome.status.value,
            response_text=result_text,
            structured_json=structured_json,
            response_sha256=digest,
            received_at=now,
            receipt_sequence=self.repository.next_receipt_sequence(session.session_id),
            validation=outcome.record(),
        )
        if not self.repository.insert_response(response):
            self._event(
                session,
                assignment_id,
                "duplicate",
                digest,
                now,
                slot=assignment.slot,
                device_public_id=device_public_id,
            )
            self.metrics.increment("responses_duplicate")
            return RecordResult("duplicate", session.session_id)
        self.metrics.increment("responses_received")
        if outcome.status == ResponseStatus.INVALID:
            self.metrics.increment("responses_invalid")
        self._log(
            "response_recorded",
            session,
            slot=assignment.slot,
            status=outcome.status.value,
            validationReasons=list(outcome.reasons),
            responseSha256=digest,
            responseChars=len(result_text) if result_text is not None else None,
            hasStructured=structured_json is not None,
            workerErrorCode=error_code,
            deviceId=device_public_id,
            message=f"response {outcome.status.value}",
        )
        if outcome.status != ResponseStatus.VALID:
            log_event(
                "warn",
                "validation",
                "response.rejected",
                f"response not valid: {outcome.status.value}",
                outcome="failure",
                session_id=session.session_id,
                task_id=session.task_id,
                assignment_id=assignment_id,
                slot=assignment.slot,
                device_public_id=device_public_id,
                error_code=error_code or (outcome.reasons[0] if outcome.reasons else None),
                status=outcome.status.value,
                reasons=list(outcome.reasons),
                responseChars=len(result_text) if result_text is not None else None,
            )
        return RecordResult("accepted", session.session_id)

    # Evaluation

    def advance(self, session_id: str, now: datetime) -> SessionRecord:
        """Move a session forward as far as its inputs allow. Safe to call repeatedly and concurrently."""
        for _ in range(8):
            session = self._require(session_id)
            before = (session.state, session.version)
            if session.state == S.COLLECTING_RESPONSES:
                self._close_collection(session, now)
            elif session.state == S.VALIDATING_RESPONSES:
                self._validate_collection(session, now)
            elif session.state == S.EVALUATING_CONSENSUS:
                self._evaluate(session, now)
            elif session.state in {S.CONSENSUS_REACHED, S.NO_CONSENSUS, S.EXECUTION_FAILED, S.FAILED, S.CANCELLED}:
                self._plan_and_settle(session, now)
            elif session.state in {S.SETTLEMENT_PENDING, S.REFUND_PENDING}:
                self._record_settlement_intent(session, now)
            current = self._require(session_id)
            if (current.state, current.version) == before:
                return current
        return self._require(session_id)

    def _close_collection(self, session: SessionRecord, now: datetime) -> None:
        assignments = self.repository.assignments(session.session_id)
        responses = {item.assignment_id for item in self.repository.responses(session.session_id)}
        deadline = session.response_deadline_at
        everyone_answered = all(item.assignment_id in responses for item in assignments)
        if not everyone_answered and (deadline is None or now < deadline):
            return
        moved = self.repository.transition(
            session.session_id,
            expected_version=session.version,
            to_state=S.VALIDATING_RESPONSES,
            reason_code=None,
            now=now,
        )
        if moved is None:
            return
        for assignment in assignments:
            if assignment.assignment_id in responses:
                continue
            timed_out = ResponseRecord(
                assignment_id=assignment.assignment_id,
                session_id=session.session_id,
                slot=assignment.slot,
                status=ResponseStatus.TIMEOUT.value,
                response_text=None,
                structured_json=None,
                response_sha256=None,
                received_at=now,
                receipt_sequence=self.repository.next_receipt_sequence(session.session_id),
                validation={"status": ResponseStatus.TIMEOUT.value, "reasons": ["RESPONSE_DEADLINE_PASSED"]},
            )
            if self.repository.insert_response(timed_out):
                self.metrics.increment("responses_timeout")
                self._log(
                    "response_timeout",
                    session,
                    slot=assignment.slot,
                    deviceId=assignment.device_public_id,
                    deadline=assignment.deadline_at.isoformat(),
                    error_code="RESPONSE_DEADLINE_PASSED",
                    message="no response before the deadline",
                )

    def _validate_collection(self, session: SessionRecord, now: datetime) -> None:
        responses = self.repository.responses(session.session_id)
        valid = [item for item in responses if item.status == ResponseStatus.VALID.value]
        if len(valid) < 2:
            failed = self.repository.transition(
                session.session_id,
                expected_version=session.version,
                to_state=S.EXECUTION_FAILED,
                reason_code="INSUFFICIENT_VALID_RESPONSES",
                now=now,
            )
            if failed is not None:
                self.metrics.increment("execution_failed")
                self._reputation(failed, responses, members=(), outcome=None, now=now)
                self._log(
                    "execution_failed",
                    failed,
                    validResponses=len(valid),
                    statuses={item.slot: item.status for item in responses},
                    error_code="INSUFFICIENT_VALID_RESPONSES",
                    message="fewer than two valid responses",
                )
            return
        self.repository.transition(
            session.session_id,
            expected_version=session.version,
            to_state=S.EVALUATING_CONSENSUS,
            reason_code=None,
            now=now,
        )

    def _comparables(self, session: SessionRecord, config: ConsensusConfig) -> dict[str, ComparableResponse]:
        strategy = strategy_for(session.task_type, config.task_type_strategies)
        valid: dict[str, ComparableResponse] = {}
        for response in self.repository.responses(session.session_id):
            if response.status != ResponseStatus.VALID.value:
                continue
            comparable = strategy.comparable(session.task_type, response.response_text or "", response.structured_json)
            if isinstance(comparable, str):
                raise ConsensusError("CONSENSUS_STORED_RESPONSE_NOT_COMPARABLE", comparable)
            valid[response.slot] = comparable
        return valid

    def _evaluate(self, session: SessionRecord, now: datetime) -> None:
        config = config_from_snapshot(session.config_snapshot)
        lease = session.evaluation_lease_until
        if lease is not None and lease > now:
            self._log("evaluation_lease_held", session, leaseUntil=lease.isoformat())
            return
        claimed = self.repository.update_fields(
            session.session_id,
            expected_version=session.version,
            now=now,
            updates={"evaluation_lease_until": now + timedelta(seconds=config.evaluation_lease_seconds)},
        )
        if claimed is None:
            self._log("cas_conflict", session, operation="evaluation_lease", message="another evaluator claimed the session")
            return
        strategy = strategy_for(session.task_type, config.task_type_strategies)
        valid = self._comparables(claimed, config)
        started = time.perf_counter()
        rules = ComparisonRules(config.required_fields(session.task_type))
        try:
            comparator = self._comparator_provider(config)
            result = evaluate_pairs(
                valid,
                strategy=strategy,
                comparator=comparator,
                rules=rules,
                context={"session_id": claimed.session_id, "task_id": claimed.task_id},
            )
        except ComparisonUnavailable as exc:
            self._comparison_failed(claimed, config, exc.code, now)
            return
        self.metrics.observe("comparison_latency_ms", result.timings.comparison_ms)
        failed_pairs = sum(1 for item in result.pairs.values() if item.status == "evaluation_failed")
        if failed_pairs:
            self.metrics.increment("comparison_pair_failures", failed_pairs)
        for pair_key, pair in result.pairs.items():
            self._log_pair(claimed, pair_key, pair, config, result.timings.comparison_ms)
        reference_events: list[tuple[str, bool]] = []
        if claimed.is_reference and claimed.reference_task_id:
            try:
                reference_events = self._reference_matches(claimed, config, valid, comparator, rules)
            except ComparisonUnavailable as exc:
                self._comparison_failed(claimed, config, exc.code, now)
                return
        self._finalize(claimed, config, result, reference_events, now, started)

    def _comparison_failed(self, session: SessionRecord, config: ConsensusConfig, detail: str, now: datetime) -> None:
        """A comparison that cannot finish is never agreement. Retry within the bound, then fail the session."""
        attempts = session.inference_attempts + 1  # stored column keeps its historical name
        self._log(
            "evaluation_unavailable",
            session,
            attempt=attempts,
            maximumAttempts=config.maximum_comparison_attempts,
            detail=detail[:120],
            error_code=detail[:96],
            message=f"comparison unavailable (attempt {attempts} of {config.maximum_comparison_attempts})",
        )
        if attempts >= config.maximum_comparison_attempts:
            failed = self.repository.transition(
                session.session_id,
                expected_version=session.version,
                to_state=S.FAILED,
                reason_code="CONSENSUS_EVALUATION_UNAVAILABLE",
                now=now,
                updates={"inference_attempts": attempts, "evaluation_lease_until": None},
            )
            if failed is not None:
                self.metrics.increment("evaluation_failed")
                self._log(
                    "evaluation_failed_terminal",
                    failed,
                    attempts=attempts,
                    maximumAttempts=config.maximum_comparison_attempts,
                    error_code="CONSENSUS_EVALUATION_UNAVAILABLE",
                    detail=detail[:120],
                    message="comparison unavailable after the bounded attempts; session failed, not agreed",
                )
            else:
                self._log("cas_conflict", session, operation="evaluation_failed_terminal")
            return
        self.repository.update_fields(
            session.session_id,
            expected_version=session.version,
            now=now,
            updates={
                "inference_attempts": attempts,
                "evaluation_lease_until": now + timedelta(seconds=config.evaluation_lease_seconds),
            },
        )

    def _reference_matches(
        self,
        session: SessionRecord,
        config: ConsensusConfig,
        valid: dict[str, ComparableResponse],
        comparator: LexicalComparator,
        rules: ComparisonRules,
    ) -> list[tuple[str, bool]]:
        reference = reference_task(str(session.reference_task_id))
        strategy = strategy_for(session.task_type, config.task_type_strategies)
        expected = strategy.comparable(session.task_type, reference.acceptable_answer, reference.structured_answer)
        if isinstance(expected, str):
            raise ConsensusError("REFERENCE_ANSWER_NOT_COMPARABLE", expected)
        matches: list[tuple[str, bool]] = []
        for slot, response in sorted(valid.items()):
            result = evaluate_pairs(
                {"A": response, "B": expected}, strategy=strategy, comparator=comparator, rules=rules
            )
            matches.append((slot, result.agreement("AB")))
        return matches

    def _finalize(
        self,
        session: SessionRecord,
        config: ConsensusConfig,
        result: PairwiseResult,
        reference_events: list[tuple[str, bool]],
        now: datetime,
        started: float,
    ) -> None:
        self.repository.save_pairs(
            session.session_id,
            [PairRecord(session.session_id, key, value.record()) for key, value in result.pairs.items()],
        )
        table = decide(result.agreement("AB"), result.agreement("AC"), result.agreement("BC"))
        responses = self.repository.responses(session.session_id)
        by_slot = {item.slot: item for item in responses}
        receipt_order = {
            item.slot: item.receipt_sequence for item in responses if item.status == ResponseStatus.VALID.value
        }
        selected = select_final_response(
            table,
            similarity_milli=result.similarity(),
            received_order=receipt_order,
            tie_break=config.majority_tie_break,
        )
        selected_response = by_slot.get(selected) if selected else None
        decision = DecisionRecord(
            session_id=session.session_id,
            outcome=table.outcome.value,
            ambiguous=table.ambiguous,
            members=table.members,
            selected_slot=selected,
            selected_assignment_id=selected_response.assignment_id if selected_response else None,
            selected_response_sha256=selected_response.response_sha256 if selected_response else None,
            reason_code=table.reason,
            algorithm_version=ALGORITHM_VERSION,
            config_sha256=session.config_sha256,
            model_versions={"comparison": result.comparison},
            pair_summary={key: value.record() for key, value in result.pairs.items()},
            validation_summary={item.slot: item.validation for item in responses},
            decided_at=now,
        )
        to_state = S.NO_CONSENSUS if table.outcome == Outcome.NO_CONSENSUS else S.CONSENSUS_REACHED
        finalized = self.repository.finalize_decision(
            decision, expected_version=session.version, to_state=to_state, now=now
        )
        if finalized is None:
            self._log("decision_race_lost", session, message="another evaluator committed the decision first")
            return
        self.metrics.increment(f"outcome_{table.outcome.value}")
        if table.ambiguous:
            self.metrics.increment("outcome_ambiguous")
        self.metrics.observe("consensus_latency_ms", int((time.perf_counter() - started) * 1000))
        self._reputation(finalized, responses, members=table.members, outcome=table.outcome, now=now)
        for slot, matched in reference_events:
            self._reference_reputation(finalized, slot, matched, now)
        self._log(
            "decision_no_consensus" if table.outcome == Outcome.NO_CONSENSUS else "decided",
            finalized,
            consensusOutcome=table.outcome.value,
            ambiguous=table.ambiguous,
            reason=table.reason,
            members=list(table.members),
            selectedSlot=selected,
            selectedSha256=decision.selected_response_sha256,
            pairs={
                key: {"status": value.status, "agree": value.agree, "similarityMilli": value.similarity_milli}
                for key, value in result.pairs.items()
            },
            validSlots=sorted(receipt_order),
            thresholdMilli=config.similarity_threshold_milli,
            decisionMs=int((time.perf_counter() - started) * 1000),
            message=f"{table.outcome.value}: {table.reason}",
        )

    # Settlement

    def _plan_and_settle(self, session: SessionRecord, now: datetime) -> None:
        if session.state not in {S.CONSENSUS_REACHED, S.NO_CONSENSUS, S.EXECUTION_FAILED, S.FAILED, S.CANCELLED}:
            return
        config = config_from_snapshot(session.config_snapshot)
        plan = build_plan(
            session=session,
            decision=self.repository.decision(session.session_id),
            assignments=self.repository.assignments(session.session_id),
            config=config,
            terminal_state=session.state,
            now=now,
        )
        stored = self.repository.save_plan(plan)
        verify_plan(stored)
        target = S.SETTLEMENT_PENDING if session.state == S.CONSENSUS_REACHED else S.REFUND_PENDING
        moved = self.repository.transition(
            session.session_id,
            expected_version=session.version,
            to_state=target,
            reason_code=None,
            now=now,
        )
        if moved is not None:
            self._record_settlement_intent(moved, now)

    def _record_settlement_intent(self, session: SessionRecord, now: datetime) -> None:
        plan = self.repository.plan(session.session_id)
        if plan is None:
            return
        attempts = self.repository.settlement_attempts(plan.settlement_id)
        if session.state == S.REFUND_PENDING and plan.reserved_atomic == 0:
            self._transition(session, S.REFUNDED, "NOTHING_RESERVED", now)
            return
        if session.state == S.REFUND_PENDING and plan.customer_release_atomic > 0:
            self._release_customer_funds(session, plan, attempts, now)
            return
        if any(item.status in {"intent_recorded", "held_pending_approval"} for item in attempts):
            return
        executor: SettlementExecutor = IntentOnlyExecutor()
        receipt = executor.execute(plan, idempotency_key(plan))
        status = "held_pending_approval" if session.state == S.REFUND_PENDING else receipt.status
        self.repository.record_settlement_attempt(
            SettlementAttemptRecord(
                settlement_id=plan.settlement_id,
                attempt=len(attempts) + 1,
                idempotency_key=idempotency_key(plan),
                executor=executor.name,
                status=status,
                detail=receipt.detail,
                external_reference=None,
                occurred_at=now,
            )
        )
        if status == "intent_recorded":
            self.metrics.increment("settlement_intents")
        elif plan.held_atomic:
            self.metrics.increment("customer_funds_held_atomic", plan.held_atomic)
        self._log("settlement_intent", session, status=status, planSha256=plan.plan_sha256)

    def _release_customer_funds(
        self,
        session: SessionRecord,
        plan: SettlementPlanRecord,
        attempts: list[SettlementAttemptRecord],
        now: datetime,
    ) -> None:
        if any(item.status == "released" for item in attempts):
            return
        if self._funds is None:
            raise ConsensusError("CONSENSUS_FUNDS_PORT_MISSING")
        released = self._funds.release(session.workspace_id, session.task_id)
        status = "released" if released else "release_failed"
        if not released:
            self._log(
                "funds_release_failed",
                session,
                error_code="CUSTOMER_FUNDS_RELEASE_FAILED",
                releaseAtomic=plan.customer_release_atomic,
                message="customer reservation release failed; plan stays refund_pending",
            )
        self.repository.record_settlement_attempt(
            SettlementAttemptRecord(
                settlement_id=plan.settlement_id,
                attempt=len(attempts) + 1,
                idempotency_key=idempotency_key(plan),
                executor="customer_reservation_release",
                status=status,
                detail=None,
                external_reference=None,
                occurred_at=now,
            )
        )
        if released:
            self.metrics.increment("customer_refunds_atomic", plan.customer_release_atomic)
            self._transition(session, S.REFUNDED, "CUSTOMER_FUNDS_RELEASED", now)

    def execute_authorized_settlement(
        self,
        session_id: str,
        *,
        executor: SettlementExecutor,
        authorization: SettlementAuthorization,
        now: datetime,
    ) -> SessionRecord:
        """Run an approved executor for a pending plan with bounded, idempotent retries.

        Nothing calls this at runtime: real settlement is not approved. It is the
        reviewed path for a future approval and is exercised by tests with an
        in-memory ledger.
        """
        if not authorization.approved_by or not authorization.approval_reference:
            raise ConsensusError("SETTLEMENT_UNAUTHORIZED")
        session = self._require(session_id)
        if session.state != S.SETTLEMENT_PENDING:
            if session.state == S.SETTLED:
                return session
            raise ConsensusError("SETTLEMENT_NOT_PENDING", session.state.value)
        plan = self.repository.plan(session_id)
        if plan is None:
            raise ConsensusError("SETTLEMENT_PLAN_MISSING")
        verify_plan(plan)
        config = config_from_snapshot(session.config_snapshot)
        if session.settlement_attempts >= config.maximum_settlement_attempts:
            raise ConsensusError("SETTLEMENT_RETRY_EXHAUSTED")
        settling = self.repository.transition(
            session_id,
            expected_version=session.version,
            to_state=S.SETTLING,
            reason_code=None,
            now=now,
            updates={"settlement_attempts": session.settlement_attempts + 1},
        )
        if settling is None:
            return self._require(session_id)
        key = idempotency_key(plan)
        attempt_number = len(self.repository.settlement_attempts(plan.settlement_id)) + 1
        try:
            receipt = executor.execute(plan, key)
        except ConsensusError:
            self._transition(settling, S.SETTLEMENT_PENDING, "SETTLEMENT_REJECTED", now)
            raise
        except Exception as exc:
            self.repository.record_settlement_attempt(
                SettlementAttemptRecord(
                    plan.settlement_id, attempt_number, key, executor.name, "failed",
                    type(exc).__name__, None, now,
                )
            )
            self.metrics.increment("settlement_failures")
            self.metrics.increment("settlement_retries")
            self._log(
                "settlement_failed",
                settling,
                error_code="SETTLEMENT_RETRYABLE_FAILURE",
                exceptionType=type(exc).__name__,
                attempt=attempt_number,
                message="settlement executor raised; will retry within the bound",
            )
            return self._transition(settling, S.SETTLEMENT_PENDING, "SETTLEMENT_RETRYABLE_FAILURE", now)
        self.repository.record_settlement_attempt(
            SettlementAttemptRecord(
                plan.settlement_id, attempt_number, key, executor.name, receipt.status,
                receipt.detail, receipt.external_reference, now,
            )
        )
        settled = self._transition(settling, S.SETTLED, "SETTLEMENT_CONFIRMED", now)
        self.metrics.increment("settlement_success")
        self.metrics.increment(
            "worker_rewards_atomic", sum(line.amount_atomic for line in plan.lines if line.kind == "worker")
        )
        self.metrics.increment(
            "treasury_rewards_atomic", sum(line.amount_atomic for line in plan.lines if line.kind == "treasury")
        )
        return settled

    def reconcile_settlement(self, session_id: str, ledger: LedgerPort, now: datetime) -> SessionRecord:
        """After a restart, resolve a session left in ``settling`` from the ledger's own record."""
        session = self._require(session_id)
        if session.state != S.SETTLING:
            return session
        plan = self.repository.plan(session_id)
        if plan is None:
            raise ConsensusError("SETTLEMENT_PLAN_MISSING")
        if ledger.has_posting(idempotency_key(plan)):
            return self._transition(session, S.SETTLED, "SETTLEMENT_RECONCILED", now)
        return self._transition(session, S.SETTLEMENT_PENDING, "SETTLEMENT_RECONCILED_NOT_POSTED", now)

    # Cancellation and recovery

    def cancel(self, session_id: str, now: datetime) -> bool:
        session = self._require(session_id)
        if session.state not in PRE_DISPATCH_STATES and session.state != S.COLLECTING_RESPONSES:
            return False
        cancelled = self.repository.transition(
            session_id,
            expected_version=session.version,
            to_state=S.CANCELLED,
            reason_code="CUSTOMER_CANCELLED",
            now=now,
        )
        if cancelled is None:
            return False
        self._log("cancelled", cancelled, error_code="CUSTOMER_CANCELLED", message="session cancelled by the customer")
        self._plan_and_settle(cancelled, now)
        return True

    def abort_before_dispatch(self, session_id: str, now: datetime) -> SessionRecord:
        """The task was never created. The existing reservation path releases funds, so the plan reserves nothing."""
        session = self._require(session_id)
        if session.state not in PRE_DISPATCH_STATES:
            raise ConsensusError("CONSENSUS_ALREADY_DISPATCHED")
        aborted = self._transition(
            session, S.CANCELLED, "TASK_CREATION_ABORTED", now, updates={"funds_reserved": False}
        )
        self._plan_and_settle(aborted, now)
        return self._require(session_id)

    def recover(self, now: datetime) -> list[str]:
        """Resume sessions after a restart or a missed trigger. Never dispatches workers."""
        touched: list[str] = []
        states = frozenset(
            {
                S.AWAITING_ELIGIBLE_WORKERS,
                S.COLLECTING_RESPONSES,
                S.VALIDATING_RESPONSES,
                S.EVALUATING_CONSENSUS,
                S.CONSENSUS_REACHED,
                S.NO_CONSENSUS,
                S.EXECUTION_FAILED,
                S.FAILED,
                S.CANCELLED,
                S.SETTLEMENT_PENDING,
                S.REFUND_PENDING,
            }
        )
        for session in self.repository.sessions_in_states(states):
            before = (session.state, session.version)
            try:
                if session.state == S.AWAITING_ELIGIBLE_WORKERS:
                    current = self.expire_selection(session.session_id, now)
                else:
                    current = self.advance(session.session_id, now)
            except Exception as exc:
                # One broken session must not stop the others from being resumed.
                log_event(
                    "error",
                    "engine",
                    "session.recover_failed",
                    "advancing a session during recovery raised",
                    outcome="failure",
                    session_id=session.session_id,
                    task_id=session.task_id,
                    error_code=exc.args[0] if isinstance(exc, ConsensusError) and exc.args else type(exc).__name__,
                    state=session.state.value,
                    exc=exc,
                )
                continue
            if (current.state, current.version) != before:
                touched.append(session.session_id)
        return touched

    # Reputation

    def _reputation(
        self,
        session: SessionRecord,
        responses: list[ResponseRecord],
        *,
        members: tuple[str, ...],
        outcome: Outcome | None,
        now: datetime,
    ) -> None:
        config = config_from_snapshot(session.config_snapshot)
        if not config.enable_reputation_updates:
            return
        assignments = {item.slot: item for item in self.repository.assignments(session.session_id)}
        for response in responses:
            assignment = assignments.get(response.slot)
            if assignment is None:
                continue
            if response.status != ResponseStatus.VALID.value:
                kind = response.status
            elif response.slot in members:
                kind = "consensus_member"
            elif outcome is None:
                kind = "valid_response_insufficient_quorum"
            elif outcome == Outcome.NO_CONSENSUS:
                kind = "no_consensus_participant"
            else:
                kind = "minority_valid_response"
            self.repository.add_reputation_event(
                ReputationEventRecord(
                    session_id=session.session_id,
                    device_public_id=assignment.device_public_id,
                    owner_principal_id=assignment.owner_principal_id,
                    kind=kind,
                    is_reference=session.is_reference,
                    detail={"slot": response.slot, "fraudClassification": "none"},
                    occurred_at=now,
                )
            )

    def _reference_reputation(self, session: SessionRecord, slot: str, matched: bool, now: datetime) -> None:
        config = config_from_snapshot(session.config_snapshot)
        self.metrics.increment("reference_matches" if matched else "reference_mismatches")
        self._log("reference_result", session, slot=slot, matched=matched, referenceTaskId=session.reference_task_id)
        if not config.enable_reputation_updates:
            return
        assignment = next(
            (item for item in self.repository.assignments(session.session_id) if item.slot == slot), None
        )
        if assignment is None:
            return
        self.repository.add_reputation_event(
            ReputationEventRecord(
                session_id=session.session_id,
                device_public_id=assignment.device_public_id,
                owner_principal_id=assignment.owner_principal_id,
                kind="reference_match" if matched else "reference_mismatch",
                is_reference=True,
                detail={"slot": slot, "referenceTaskId": session.reference_task_id},
                occurred_at=now,
            )
        )

    # Helpers

    def _require(self, session_id: str) -> SessionRecord:
        session = self.repository.session(session_id)
        if session is None:
            raise ConsensusError("CONSENSUS_SESSION_UNKNOWN")
        return session

    def _transition(
        self,
        session: SessionRecord,
        target: SessionState,
        reason_code: str | None,
        now: datetime,
        *,
        updates: dict[str, object] | None = None,
    ) -> SessionRecord:
        moved = self.repository.transition(
            session.session_id,
            expected_version=session.version,
            to_state=target,
            reason_code=reason_code,
            now=now,
            updates=updates,
        )
        if moved is None:
            self._log(
                "cas_conflict",
                session,
                operation=f"transition_to_{target.value}",
                expectedVersion=session.version,
                error_code="CONSENSUS_CONCURRENT_UPDATE",
                message="state changed concurrently; transition not applied",
            )
            raise ConsensusError("CONSENSUS_CONCURRENT_UPDATE")
        self._log(
            "state_transition",
            moved,
            fromState=session.state.value,
            toState=target.value,
            reasonCode=reason_code,
            version=moved.version,
        )
        return moved

    def _event(
        self,
        session: SessionRecord,
        assignment_id: str,
        kind: str,
        digest: str | None,
        now: datetime,
        **fields: object,
    ) -> None:
        self.repository.record_response_event(ResponseEventRecord(session.session_id, assignment_id, kind, digest, now))
        self._log(
            f"response_{kind}",
            session,
            assignmentId=assignment_id,
            responseSha256=digest,
            message=f"{kind} response ignored",
            **fields,
        )

    def _log_pair(
        self, session: SessionRecord, key: str, pair: PairEvaluation, config: ConsensusConfig, comparison_ms: int
    ) -> None:
        lexical = pair.lexical or {}
        failed = pair.status == "evaluation_failed"
        self._log(
            "pair_evaluation_failed" if failed else "pair_evaluated",
            session,
            pair=key,
            status=pair.status,
            agree=pair.agree,
            similarityMilli=pair.similarity_milli,
            thresholdMilli=config.similarity_threshold_milli,
            lexical=lexical,
            conflicts=list(pair.deterministic_conflicts),
            reasons=list(pair.reasons),
            comparisonMs=comparison_ms,
            error_code=pair.reasons[-1] if failed and pair.reasons else None,
            message=f"pair {key} {pair.status}",
        )

    def _log(self, event: str, session: SessionRecord, **fields: Any) -> None:
        """Structured event for this session: Python log plus ``public.consensus_events``."""
        level, outcome, code = _EVENT_LEVELS.get(event, ("info", "none", event))
        slot = fields.pop("slot", None)
        message = str(fields.pop("message", "")) or code
        error_code = fields.pop("error_code", None)
        log_event(
            level,
            "engine",
            code,
            message,
            outcome=outcome,
            session_id=session.session_id,
            task_id=session.task_id,
            slot=slot if isinstance(slot, str) else None,
            error_code=error_code if isinstance(error_code, str) else None,
            correlationId=session.correlation_id,
            state=session.state.value,
            **fields,
        )
