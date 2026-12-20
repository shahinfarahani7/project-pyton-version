"""Immutable settlement plans and settlement executors.

Amounts are integer token atomic units from the canonical economy policy. The
split comes from ``split_released`` and must equal the configured MVP matrix.
Only the intent-only executor is reachable from the engine: real settlement is
not approved, and the on-chain executor is deliberately blocked.
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from edgemint.consensus.config import ConsensusConfig
from edgemint.consensus.decision import Outcome
from edgemint.consensus.errors import ConsensusError
from edgemint.consensus.records import (
    AssignmentRecord,
    DecisionRecord,
    SessionRecord,
    SettlementLine,
    SettlementPlanRecord,
)
from edgemint.consensus.states import SessionState

POLICY_CONSENSUS = "consensus_split"
POLICY_REFERENCE = "reference_funding_unapproved"


def _settlement_id(session_id: str) -> str:
    return "stl_" + hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:24]


def _validate_owner(owner: str) -> str:
    try:
        return str(UUID(owner))
    except (ValueError, TypeError) as exc:
        raise ConsensusError("SETTLEMENT_RECIPIENT_INVALID") from exc


def plan_sha256(plan: SettlementPlanRecord) -> str:
    body = asdict(plan)
    body.pop("plan_sha256", None)
    body.pop("created_at", None)
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _consensus_lines(
    decision: DecisionRecord,
    assignments: list[AssignmentRecord],
    config: ConsensusConfig,
) -> tuple[SettlementLine, ...]:
    from edgemint.economy.fibonai_token import cached_economy, split_released

    reserved = config.task_cost_atomic
    by_slot = {item.slot: item for item in assignments}
    members = decision.members
    if any(slot not in by_slot for slot in members):
        raise ConsensusError("SETTLEMENT_MEMBER_WITHOUT_ASSIGNMENT")
    if decision.outcome == Outcome.FULL_CONSENSUS.value:
        if len(members) != 3:
            raise ConsensusError("SETTLEMENT_FULL_REQUIRES_THREE")
        payout = split_released(reserved, "full", 3, policy=cached_economy())
        expected_each, expected_treasury = config.worker_reward_atomic, config.full_treasury_atomic
    elif decision.outcome == Outcome.MAJORITY_CONSENSUS.value:
        if len(members) != 2:
            raise ConsensusError("SETTLEMENT_MAJORITY_REQUIRES_TWO")
        payout = split_released(reserved, "partial_pair", 2, policy=cached_economy())
        expected_each, expected_treasury = config.worker_reward_atomic, config.majority_treasury_atomic
    else:
        raise ConsensusError("SETTLEMENT_OUTCOME_HAS_NO_REWARD")
    if payout.each_atomic != expected_each or payout.treasury_atomic != expected_treasury:
        raise ConsensusError("SETTLEMENT_SPLIT_DIVERGES_FROM_TOKENOMICS")
    workers = tuple(
        SettlementLine(
            kind="worker",
            recipient_id=_validate_owner(by_slot[slot].owner_principal_id),
            amount_atomic=payout.each_atomic,
            slot=slot,
            device_public_id=by_slot[slot].device_public_id,
        )
        for slot in sorted(members)
    )
    treasury = SettlementLine(kind="treasury", recipient_id=config.treasury_account_id, amount_atomic=payout.treasury_atomic)
    return (*workers, treasury)


def build_plan(
    *,
    session: SessionRecord,
    decision: DecisionRecord | None,
    assignments: list[AssignmentRecord],
    config: ConsensusConfig,
    terminal_state: SessionState,
    now: datetime,
) -> SettlementPlanRecord:
    reserved = config.task_cost_atomic if session.funds_reserved and not session.is_reference else 0
    lines: tuple[SettlementLine, ...] = ()
    release = held = 0
    if session.is_reference:
        policy = POLICY_REFERENCE
    elif not session.funds_reserved:
        policy = "nothing_reserved"
    elif terminal_state == SessionState.CONSENSUS_REACHED:
        if decision is None:
            raise ConsensusError("SETTLEMENT_BEFORE_DECISION")
        policy = POLICY_CONSENSUS
        lines = _consensus_lines(decision, assignments, config)
    else:
        policy = {
            SessionState.NO_CONSENSUS: config.no_consensus_policy,
            SessionState.EXECUTION_FAILED: config.execution_failure_policy,
            SessionState.FAILED: config.execution_failure_policy,
            SessionState.CANCELLED: config.cancellation_policy,
        }.get(terminal_state, "")
        if not policy:
            raise ConsensusError("SETTLEMENT_STATE_NOT_TERMINAL", terminal_state.value)
        if policy == "refund_customer":
            release = reserved
        else:
            held = reserved
    paid = sum(line.amount_atomic for line in lines)
    if any(type(line.amount_atomic) is not int or line.amount_atomic < 0 for line in lines):
        raise ConsensusError("SETTLEMENT_AMOUNT_INVALID")
    if paid + release + held != reserved:
        raise ConsensusError("SETTLEMENT_NOT_CONSERVED")
    draft = SettlementPlanRecord(
        settlement_id=_settlement_id(session.session_id),
        session_id=session.session_id,
        task_id=session.task_id,
        workspace_id=session.workspace_id,
        outcome=decision.outcome if decision is not None else terminal_state.value,
        policy=policy,
        reserved_atomic=reserved,
        lines=lines,
        customer_release_atomic=release,
        held_atomic=held,
        plan_sha256="",
        created_at=now,
    )
    return SettlementPlanRecord(**{**asdict(draft), "lines": lines, "plan_sha256": plan_sha256(draft)})


def verify_plan(plan: SettlementPlanRecord) -> None:
    if plan_sha256(plan) != plan.plan_sha256:
        raise ConsensusError("SETTLEMENT_PLAN_TAMPERED")
    paid = sum(line.amount_atomic for line in plan.lines)
    if paid + plan.customer_release_atomic + plan.held_atomic != plan.reserved_atomic:
        raise ConsensusError("SETTLEMENT_NOT_CONSERVED")


def idempotency_key(plan: SettlementPlanRecord) -> str:
    return f"{plan.settlement_id}:{plan.plan_sha256[:16]}"


@dataclass(frozen=True, slots=True)
class ExecutionReceipt:
    status: str
    external_reference: str | None = None
    detail: str | None = None


class SettlementExecutor(Protocol):
    name: str

    def execute(self, plan: SettlementPlanRecord, key: str) -> ExecutionReceipt: ...


class IntentOnlyExecutor:
    """Records what would be paid. Moves no funds."""

    name = "intent_only"

    def execute(self, plan: SettlementPlanRecord, key: str) -> ExecutionReceipt:
        verify_plan(plan)
        return ExecutionReceipt("intent_recorded", None, "REAL_SETTLEMENT_NOT_APPROVED")


class OnchainSettlementExecutor:
    """No blockchain settlement exists in this repository and none is approved."""

    name = "onchain"

    def execute(self, plan: SettlementPlanRecord, key: str) -> ExecutionReceipt:
        raise ConsensusError("SETTLEMENT_ONCHAIN_BLOCKED")


@dataclass(frozen=True, slots=True)
class SettlementAuthorization:
    approved_by: str
    approval_reference: str


class LedgerPort(Protocol):
    def has_posting(self, key: str) -> bool: ...

    def post(self, plan: SettlementPlanRecord, key: str) -> str: ...


class OffchainFibonLedgerExecutor:
    """Posts a verified plan to an off-chain FIBON ledger exactly once.

    The engine never constructs this executor: configuration rejects real
    settlement. It exists so the posting rules can be tested and reviewed.
    """

    name = "offchain_fibon_ledger"

    def __init__(self, ledger: LedgerPort, authorization: SettlementAuthorization | None) -> None:
        self._ledger = ledger
        self._authorization = authorization

    def execute(self, plan: SettlementPlanRecord, key: str) -> ExecutionReceipt:
        if self._authorization is None or not self._authorization.approved_by:
            raise ConsensusError("SETTLEMENT_UNAUTHORIZED")
        verify_plan(plan)
        if key != idempotency_key(plan):
            raise ConsensusError("SETTLEMENT_IDEMPOTENCY_KEY_MISMATCH")
        if self._ledger.has_posting(key):
            return ExecutionReceipt("settled", key, "ALREADY_POSTED")
        reference = self._ledger.post(plan, key)
        return ExecutionReceipt("settled", reference, None)


class MemoryLedger:
    """In-process ledger used to test posting rules; it is not a production ledger."""

    def __init__(self, *, fail_times: int = 0) -> None:
        self._lock = threading.Lock()
        self.balances: dict[str, int] = {}
        self.postings: dict[str, SettlementPlanRecord] = {}
        self.fail_times = fail_times

    def has_posting(self, key: str) -> bool:
        with self._lock:
            return key in self.postings

    def post(self, plan: SettlementPlanRecord, key: str) -> str:
        with self._lock:
            if self.fail_times > 0:
                self.fail_times -= 1
                raise ConnectionError("LEDGER_UNAVAILABLE")
            if key in self.postings:
                return key
            for line in plan.lines:
                self.balances[line.recipient_id] = self.balances.get(line.recipient_id, 0) + line.amount_atomic
            if plan.customer_release_atomic:
                customer = f"customer:{plan.workspace_id}"
                self.balances[customer] = self.balances.get(customer, 0) + plan.customer_release_atomic
            self.postings[key] = plan
            return key
