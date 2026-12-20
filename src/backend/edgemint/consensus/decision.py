"""Deterministic three-response decision table and final response selection.

Agreement is not transitive. Two competing majorities are recorded as ambiguous
and finalized without consensus; no group is chosen arbitrarily.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from edgemint.consensus.errors import ConsensusError


class Outcome(StrEnum):
    FULL_CONSENSUS = "full_consensus"
    MAJORITY_CONSENSUS = "majority_consensus"
    NO_CONSENSUS = "no_consensus"


@dataclass(frozen=True, slots=True)
class TableDecision:
    outcome: Outcome
    members: tuple[str, ...]
    ambiguous: bool
    reason: str


_TABLE: dict[tuple[bool, bool, bool], TableDecision] = {
    (True, True, True): TableDecision(Outcome.FULL_CONSENSUS, ("A", "B", "C"), False, "ALL_PAIRS_AGREE"),
    (True, False, False): TableDecision(Outcome.MAJORITY_CONSENSUS, ("A", "B"), False, "ONLY_AB_AGREE"),
    (False, True, False): TableDecision(Outcome.MAJORITY_CONSENSUS, ("A", "C"), False, "ONLY_AC_AGREE"),
    (False, False, True): TableDecision(Outcome.MAJORITY_CONSENSUS, ("B", "C"), False, "ONLY_BC_AGREE"),
    (False, False, False): TableDecision(Outcome.NO_CONSENSUS, (), False, "NO_COMPATIBLE_PAIR"),
    (True, True, False): TableDecision(Outcome.NO_CONSENSUS, (), True, "AMBIGUOUS_COMPETING_MAJORITIES"),
    (True, False, True): TableDecision(Outcome.NO_CONSENSUS, (), True, "AMBIGUOUS_COMPETING_MAJORITIES"),
    (False, True, True): TableDecision(Outcome.NO_CONSENSUS, (), True, "AMBIGUOUS_COMPETING_MAJORITIES"),
}


def decide(ab: bool, ac: bool, bc: bool) -> TableDecision:
    for value in (ab, ac, bc):
        if type(value) is not bool:
            raise ConsensusError("CONSENSUS_AGREEMENT_NOT_BOOLEAN")
    return _TABLE[(ab, ac, bc)]


def _pair_key(left: str, right: str) -> str:
    return "".join(sorted((left, right)))


def select_final_response(
    decision: TableDecision,
    *,
    similarity_milli: dict[str, int | None],
    received_order: dict[str, int],
    tie_break: str,
) -> str | None:
    """Pick one original worker response. Responses are never merged or edited.

    Full consensus: highest average similarity to the other two, then lowest slot.
    Majority: the configured stable tie-break between the two members.
    """
    if decision.outcome == Outcome.NO_CONSENSUS:
        return None
    if decision.outcome == Outcome.FULL_CONSENSUS:
        def total(slot: str) -> int:
            others = [other for other in decision.members if other != slot]
            values = [similarity_milli.get(_pair_key(slot, other)) for other in others]
            if any(value is None for value in values):
                raise ConsensusError("CONSENSUS_SIMILARITY_MISSING")
            return sum(int(value) for value in values if value is not None)

        return sorted(decision.members, key=lambda slot: (-total(slot), slot))[0]
    if tie_break == "lowest_slot":
        return sorted(decision.members)[0]
    if tie_break == "earliest_valid_receipt":
        return sorted(decision.members, key=lambda slot: (received_order.get(slot, 1 << 30), slot))[0]
    raise ConsensusError("CONSENSUS_TIE_BREAK_UNKNOWN", tie_break)
