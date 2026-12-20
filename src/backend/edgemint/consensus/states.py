"""Consensus session states and the only transitions allowed between them.

There is no expansion state and no second round. Settlement failures move back
to ``settlement_pending``; they never return to worker execution.
"""

from __future__ import annotations

from enum import StrEnum

from edgemint.consensus.errors import ConsensusError


class SessionState(StrEnum):
    CREATED = "created"
    AWAITING_FUNDS_RESERVATION = "awaiting_funds_reservation"
    FUNDS_RESERVED = "funds_reserved"
    AWAITING_ELIGIBLE_WORKERS = "awaiting_eligible_workers"
    DISPATCHING = "dispatching"
    COLLECTING_RESPONSES = "collecting_responses"
    VALIDATING_RESPONSES = "validating_responses"
    EVALUATING_CONSENSUS = "evaluating_consensus"
    CONSENSUS_REACHED = "consensus_reached"
    NO_CONSENSUS = "no_consensus"
    EXECUTION_FAILED = "execution_failed"
    SETTLEMENT_PENDING = "settlement_pending"
    SETTLING = "settling"
    SETTLED = "settled"
    REFUND_PENDING = "refund_pending"
    REFUNDED = "refunded"
    CANCELLED = "cancelled"
    FAILED = "failed"


S = SessionState

TRANSITIONS: dict[SessionState, frozenset[SessionState]] = {
    S.CREATED: frozenset({S.AWAITING_FUNDS_RESERVATION, S.CANCELLED, S.FAILED}),
    S.AWAITING_FUNDS_RESERVATION: frozenset({S.FUNDS_RESERVED, S.CANCELLED, S.FAILED}),
    S.FUNDS_RESERVED: frozenset({S.AWAITING_ELIGIBLE_WORKERS, S.CANCELLED}),
    S.AWAITING_ELIGIBLE_WORKERS: frozenset({S.DISPATCHING, S.EXECUTION_FAILED, S.CANCELLED}),
    S.DISPATCHING: frozenset({S.COLLECTING_RESPONSES, S.EXECUTION_FAILED}),
    S.COLLECTING_RESPONSES: frozenset({S.VALIDATING_RESPONSES, S.CANCELLED}),
    S.VALIDATING_RESPONSES: frozenset({S.EVALUATING_CONSENSUS, S.EXECUTION_FAILED}),
    S.EVALUATING_CONSENSUS: frozenset({S.CONSENSUS_REACHED, S.NO_CONSENSUS, S.FAILED}),
    S.CONSENSUS_REACHED: frozenset({S.SETTLEMENT_PENDING}),
    S.NO_CONSENSUS: frozenset({S.REFUND_PENDING}),
    S.EXECUTION_FAILED: frozenset({S.REFUND_PENDING}),
    S.CANCELLED: frozenset({S.REFUND_PENDING}),
    S.FAILED: frozenset({S.REFUND_PENDING}),
    S.SETTLEMENT_PENDING: frozenset({S.SETTLING}),
    S.SETTLING: frozenset({S.SETTLED, S.SETTLEMENT_PENDING}),
    S.REFUND_PENDING: frozenset({S.REFUNDED}),
    S.SETTLED: frozenset(),
    S.REFUNDED: frozenset(),
}

DECIDED_STATES = frozenset(
    {
        S.CONSENSUS_REACHED,
        S.NO_CONSENSUS,
        S.EXECUTION_FAILED,
        S.FAILED,
        S.CANCELLED,
        S.SETTLEMENT_PENDING,
        S.SETTLING,
        S.SETTLED,
        S.REFUND_PENDING,
        S.REFUNDED,
    }
)

PRE_DISPATCH_STATES = frozenset(
    {S.CREATED, S.AWAITING_FUNDS_RESERVATION, S.FUNDS_RESERVED, S.AWAITING_ELIGIBLE_WORKERS}
)


def assert_transition(current: SessionState, target: SessionState) -> None:
    if target not in TRANSITIONS[current]:
        raise ConsensusError("CONSENSUS_INVALID_TRANSITION", f"{current.value}->{target.value}")


def portal_status(state: SessionState) -> tuple[str, str] | None:
    """Lifecycle and execution status the portal task row shows for this state."""
    if state in {S.CONSENSUS_REACHED, S.SETTLEMENT_PENDING, S.SETTLING, S.SETTLED}:
        return "succeeded", "completed"
    if state in {S.NO_CONSENSUS, S.EXECUTION_FAILED, S.FAILED}:
        return "failed", "failed"
    if state == S.CANCELLED:
        return "cancelled", "cancelled"
    if state in {S.COLLECTING_RESPONSES, S.VALIDATING_RESPONSES, S.EVALUATING_CONSENSUS}:
        return "running", "running"
    return None
