from __future__ import annotations

import itertools

import pytest

from edgemint.consensus.decision import Outcome, decide, select_final_response
from edgemint.consensus.errors import ConsensusError


@pytest.mark.parametrize(
    ("ab", "ac", "bc", "outcome", "members", "ambiguous"),
    [
        (True, True, True, Outcome.FULL_CONSENSUS, ("A", "B", "C"), False),  # C01
        (True, False, False, Outcome.MAJORITY_CONSENSUS, ("A", "B"), False),  # C02
        (False, True, False, Outcome.MAJORITY_CONSENSUS, ("A", "C"), False),  # C03
        (False, False, True, Outcome.MAJORITY_CONSENSUS, ("B", "C"), False),  # C04
        (False, False, False, Outcome.NO_CONSENSUS, (), False),  # C05
        (True, True, False, Outcome.NO_CONSENSUS, (), True),  # C06
        (True, False, True, Outcome.NO_CONSENSUS, (), True),  # C06
        (False, True, True, Outcome.NO_CONSENSUS, (), True),  # C06
    ],
)
def test_decision_table_rows(ab, ac, bc, outcome, members, ambiguous) -> None:
    decision = decide(ab, ac, bc)
    assert decision.outcome == outcome
    assert decision.members == members
    assert decision.ambiguous is ambiguous


def test_every_combination_is_covered_and_never_picks_a_group_when_two_compete() -> None:
    for ab, ac, bc in itertools.product([True, False], repeat=3):
        decision = decide(ab, ac, bc)
        if sum((ab, ac, bc)) == 2:
            assert decision.outcome == Outcome.NO_CONSENSUS
            assert decision.reason == "AMBIGUOUS_COMPETING_MAJORITIES"
            assert decision.members == ()


def test_non_boolean_agreement_is_rejected() -> None:
    with pytest.raises(ConsensusError):
        decide(1, True, True)  # type: ignore[arg-type]


def test_full_consensus_selects_highest_average_similarity_original() -> None:
    decision = decide(True, True, True)
    chosen = select_final_response(
        decision,
        similarity_milli={"AB": 900, "AC": 880, "BC": 950},
        received_order={"A": 0, "B": 1, "C": 2},
        tie_break="lowest_slot",
    )
    assert chosen == "B"


def test_full_consensus_tie_falls_back_to_lowest_slot() -> None:
    decision = decide(True, True, True)
    chosen = select_final_response(
        decision,
        similarity_milli={"AB": 900, "AC": 900, "BC": 900},
        received_order={},
        tie_break="lowest_slot",
    )
    assert chosen == "A"


def test_majority_tie_break_policies_are_stable() -> None:
    decision = decide(False, False, True)
    by_slot = select_final_response(
        decision, similarity_milli={}, received_order={"B": 5, "C": 1}, tie_break="lowest_slot"
    )
    by_receipt = select_final_response(
        decision, similarity_milli={}, received_order={"B": 5, "C": 1}, tie_break="earliest_valid_receipt"
    )
    assert by_slot == "B"
    assert by_receipt == "C"


def test_no_consensus_selects_nothing() -> None:
    assert (
        select_final_response(
            decide(False, False, False), similarity_milli={}, received_order={}, tie_break="lowest_slot"
        )
        is None
    )
