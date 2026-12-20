"""Pairwise agreement with the real deterministic comparison. No model, mock or network is involved.

Persian text uses escapes (see test_similarity.py). Tests marked KNOWN LIMITATION pin down
what lexical comparison cannot do; they document behavior, they do not bless it as correct.
"""

from __future__ import annotations

import json

import pytest

from edgemint.consensus.agreement import evaluate_pairs
from edgemint.consensus.deterministic_checks import ComparisonRules
from edgemint.consensus.similarity import ComparisonUnavailable, LexicalComparator, SimilarityParams
from edgemint.consensus.validation import (
    ClassificationStrategy,
    ComparableResponse,
    FreeTextStrategy,
    StructuredJsonStrategy,
    validate_response,
)
from tests.consensus.harness import BERLIN, FlakyComparator, PARIS


def _comparator(**changes: int) -> LexicalComparator:
    values = {
        "jaccard_weight_milli": 600,
        "levenshtein_weight_milli": 400,
        "threshold_milli": 850,
        "maximum_chars": 10_000,
        "time_budget_ms": 2000,
    } | changes
    return LexicalComparator(SimilarityParams(**values))


def _free(**texts: str):
    valid = {slot: ComparableResponse(text) for slot, text in texts.items()}
    return evaluate_pairs(valid, strategy=FreeTextStrategy(), comparator=_comparator())


def _structured(left: object, right: object, *, required: tuple[str, ...] = (), third: object = None):
    valid = {
        "A": ComparableResponse(json.dumps(left, sort_keys=True), structured=left),
        "B": ComparableResponse(json.dumps(right, sort_keys=True), structured=right),
    }
    if third is not None:
        valid["C"] = ComparableResponse(json.dumps(third, sort_keys=True), structured=third)
    return evaluate_pairs(
        valid,
        strategy=StructuredJsonStrategy(),
        comparator=_comparator(),
        rules=ComparisonRules(required_fields=required),
    )


def _labels(a: str, b: str):
    valid = {slot: ComparableResponse(label, label=label) for slot, label in {"A": a, "B": b}.items()}
    return evaluate_pairs(valid, strategy=ClassificationStrategy(), comparator=_comparator())


# Agreement


def test_identical_responses_agree_with_perfect_similarity() -> None:
    result = _free(A=PARIS[0], B=PARIS[0], C=PARIS[0])
    assert all(result.agreement(pair) for pair in ("AB", "AC", "BC"))
    assert result.similarity() == {"AB": 1000, "AC": 1000, "BC": 1000}
    assert result.pairs["AB"].lexical["exactMatch"] is True


def test_three_close_wordings_agree_pairwise_and_record_the_lexical_breakdown() -> None:
    result = _free(A=PARIS[0], B=PARIS[1], C=PARIS[2])
    assert all(result.agreement(pair) for pair in ("AB", "AC", "BC"))
    pair = result.pairs["AC"]
    assert pair.status == "agree" and pair.reasons == []
    assert set(pair.lexical) == {"jaccardMilli", "levenshteinMilli", "finalMilli", "exactMatch"}
    assert pair.similarity_milli == pair.lexical["finalMilli"] >= 850
    assert result.comparison["algorithm"] == "lexical-jaccard-levenshtein-v1"


def test_minor_spelling_difference_in_a_long_response_still_agrees() -> None:
    result = _free(A=PARIS[0], B=PARIS[0].replace("Seine", "Seinne"))
    assert result.agreement("AB") is True


def test_persian_responses_with_arabic_letters_and_different_digits_agree() -> None:
    persian = "\u062c\u0645\u0639\u06cc\u062a \u0634\u0647\u0631 \u06f1\u06f2\u06f0\u06f0 \u0646\u0641\u0631 \u0627\u0633\u062a \u0648 \u0628\u0647 \u0631\u0634\u062f \u0627\u062f\u0627\u0645\u0647 \u0645\u06cc\u200c\u062f\u0647\u062f"
    arabic_forms = (
        "\u062c\u0645\u0639\u064a\u062a \u0634\u0647\u0631 1200 \u0646\u0641\u0631 \u0627\u0633\u062a \u0648 \u0628\u0647 \u0631\u0634\u062f \u0627\u062f\u0627\u0645\u0647 \u0645\u064a \u062f\u0647\u062f"
    )
    result = _free(A=persian, B=arabic_forms)
    assert result.agreement("AB") is True
    assert result.pairs["AB"].lexical["exactMatch"] is True


def test_numeric_representations_of_one_value_agree() -> None:
    base = "The invoice for the consulting engagement in November totals {} EUR including all agreed fees."
    forms = [base.format(value) for value in ("1,250.00", "1250", "\u06f1\u06f2\u06f5\u06f0")]
    result = _free(A=forms[0], B=forms[1], C=forms[2])
    assert all(result.agreement(pair) for pair in ("AB", "AC", "BC"))


def test_additional_non_conflicting_details_are_not_a_conflict() -> None:
    base = (
        "The package leaves the main warehouse tomorrow morning and reaches the customer address "
        "within the usual delivery window after the payment has cleared"
    )
    extended = base + " and weighs 5 kg"
    result = _free(A=base, B=extended)
    assert result.pairs["AB"].deterministic_conflicts == ()
    assert result.agreement("AB") is True


def test_a_much_longer_elaboration_can_fall_below_the_threshold() -> None:
    """KNOWN LIMITATION: no conflict is found, but the lexical score alone rejects heavy elaboration."""
    result = _free(A="Paris is the capital of France.", B="Paris is the capital of France and also its largest city.")
    assert result.pairs["AB"].deterministic_conflicts == ()
    assert result.pairs["AB"].reasons == ["SIMILARITY_BELOW_THRESHOLD"]


# Disagreement and overrides


def test_similar_text_with_a_negation_conflict_is_rejected_despite_high_similarity() -> None:
    a = "The medication is safe for children and can be taken twice a day with food after meals."
    b = a.replace("is safe", "is not safe")
    result = _free(A=a, B=b)
    pair = result.pairs["AB"]
    assert pair.similarity_milli >= 850
    assert pair.agree is False and pair.status == "disagree"
    assert pair.deterministic_conflicts == ("NEGATION_MISMATCH",)
    assert pair.reasons == ["DETERMINISTIC_CONFLICT"]


def test_similar_text_with_conflicting_critical_values_is_rejected() -> None:
    template = "The invoice number {} for the consulting engagement in November totals {} EUR including all agreed fees."
    amount = _free(A=template.format("ORD-2041", "1,250"), B=template.format("ORD-2041", "1,520"))
    assert amount.pairs["AB"].similarity_milli >= 850
    assert amount.pairs["AB"].deterministic_conflicts == ("QUANTITY_MISMATCH",)  # an amount bound to EUR
    plain = _free(
        A="The committee approved the proposal after a vote of 7 to 2 during the long afternoon session.",
        B="The committee approved the proposal after a vote of 7 to 3 during the long afternoon session.",
    )
    assert plain.pairs["AB"].similarity_milli >= 850
    assert plain.pairs["AB"].deterministic_conflicts == ("NUMERIC_VALUE_MISMATCH",)
    identifier = _free(A=template.format("ORD-2041", "1,250"), B=template.format("ORD-2014", "1,250"))
    assert identifier.pairs["AB"].deterministic_conflicts == ("IDENTIFIER_MISMATCH",)
    unit = _free(
        A="The sample weighs 5 kg according to the final laboratory measurement protocol.",
        B="The sample weighs 5 g according to the final laboratory measurement protocol.",
    )
    assert unit.pairs["AB"].deterministic_conflicts == ("UNIT_MISMATCH",)
    assert unit.agreement("AB") is False


def test_different_content_is_below_the_threshold() -> None:
    result = _free(A=PARIS[0], B=BERLIN)
    assert result.pairs["AB"].reasons == ["SIMILARITY_BELOW_THRESHOLD"]
    assert result.pairs["AB"].agree is False


def test_a_lower_threshold_accepts_what_the_default_rejects_but_never_a_conflict() -> None:
    left, right = "The capital of France is Paris.", "The capital of France is indeed Paris."
    strict = evaluate_pairs(
        {"A": ComparableResponse(left), "B": ComparableResponse(right)},
        strategy=FreeTextStrategy(),
        comparator=_comparator(),
    )
    relaxed = evaluate_pairs(
        {"A": ComparableResponse(left), "B": ComparableResponse(right)},
        strategy=FreeTextStrategy(),
        comparator=_comparator(threshold_milli=800),
    )
    assert strict.agreement("AB") is False and relaxed.agreement("AB") is True
    contradicted = evaluate_pairs(
        {"A": ComparableResponse("The drug is safe for children."), "B": ComparableResponse("The drug is not safe for children.")},
        strategy=FreeTextStrategy(),
        comparator=_comparator(threshold_milli=0),
    )
    assert contradicted.agreement("AB") is False


def test_different_wording_with_the_same_meaning_is_a_false_disagreement() -> None:
    """KNOWN LIMITATION: a lexical measure cannot see that these two mean the same thing."""
    result = _free(
        A="Water boils at 100 degrees Celsius at sea level.",
        B="At sea level, water reaches its boiling point at 100 \u00b0C.",
    )
    assert result.pairs["AB"].deterministic_conflicts == ()
    assert result.pairs["AB"].reasons == ["SIMILARITY_BELOW_THRESHOLD"]


def test_antonym_without_a_shared_negation_is_not_detected_when_the_word_is_unknown() -> None:
    """KNOWN LIMITATION: an opposite that is neither negated nor in the small lexicon passes the checks."""
    left = "The committee accepted the proposal about the new building near the river this week."
    right = "The committee dismissed the proposal about the new building near the river this week."
    result = _free(A=left, B=right)
    assert result.pairs["AB"].deterministic_conflicts == ()
    assert result.agreement("AB") is True


def test_swapped_values_are_not_detected() -> None:
    """KNOWN LIMITATION: the same numbers attached to different things look identical to the rules."""
    left = "The warehouse ships 3 pallets of apples and 5 pallets of oranges to the harbor every Monday morning."
    right = "The warehouse ships 5 pallets of apples and 3 pallets of oranges to the harbor every Monday morning."
    assert _free(A=left, B=right).agreement("AB") is True


# Invalid members and failures


def test_invalid_member_pairs_are_not_evaluated() -> None:
    result = _free(A=PARIS[0], B=PARIS[1])
    assert result.pairs["AC"].status == "not_evaluated"
    assert result.pairs["BC"].status == "not_evaluated"
    assert result.pairs["AC"].reasons == ["RESPONSE_NOT_VALID"]
    assert result.agreement("AB") is True


def test_text_beyond_the_comparison_limit_fails_only_its_pairs_and_never_agrees() -> None:
    valid = {
        "A": ComparableResponse(PARIS[0]),
        "B": ComparableResponse(PARIS[1]),
        "C": ComparableResponse("x " * 60),
    }
    result = evaluate_pairs(valid, strategy=FreeTextStrategy(), comparator=_comparator(maximum_chars=100))
    assert result.agreement("AB") is True
    for pair in ("AC", "BC"):
        assert result.pairs[pair].status == "evaluation_failed"
        assert result.pairs[pair].agree is False
        assert result.pairs[pair].reasons == ["COMPARISON_INPUT_TOO_LONG"]


def test_comparison_outage_raises_instead_of_reporting_agreement() -> None:
    flaky = FlakyComparator(SimilarityParams(600, 400, 850, 10_000, 2000), fail_times=1)
    valid = {"A": ComparableResponse(PARIS[0]), "B": ComparableResponse(PARIS[0])}
    with pytest.raises(ComparisonUnavailable):
        evaluate_pairs(valid, strategy=FreeTextStrategy(), comparator=flaky)


def test_unexpected_comparator_error_becomes_an_unavailable_comparison() -> None:
    class Broken(LexicalComparator):
        def score(self, left, right):  # type: ignore[no-untyped-def]
            raise RuntimeError("boom")

    valid = {"A": ComparableResponse(PARIS[0]), "B": ComparableResponse(PARIS[1])}
    with pytest.raises(ComparisonUnavailable, match="COMPARISON_FAILED:RuntimeError"):
        evaluate_pairs(valid, strategy=FreeTextStrategy(), comparator=Broken(_comparator().params))


def test_empty_and_punctuation_only_responses_are_invalid_before_comparison() -> None:
    def check(text: str | None) -> tuple[str, tuple[str, ...]]:
        outcome = validate_response(
            task_type="text.direct",
            task_type_strategies={"text.direct": "free_text"},
            result_text=text,
            structured_json=None,
            error_code=None,
            minimum_chars=1,
            maximum_chars=8000,
            payload_sha256_expected="a" * 64,
            payload_sha256_current="a" * 64,
        )
        return outcome.status.value, outcome.reasons

    assert check("") == ("invalid", ("RESPONSE_EMPTY",))
    assert check("   \n") == ("invalid", ("RESPONSE_EMPTY",))
    assert check("?!... ---") == ("invalid", ("RESPONSE_NO_COMPARABLE_CONTENT",))
    assert check("Paris")[0] == "valid"


# Classification


def test_equal_labels_agree_with_perfect_similarity() -> None:
    result = _labels("Positive", " positive. ")
    assert result.agreement("AB") is True
    assert result.pairs["AB"].similarity_milli == 1000


def test_different_labels_disagree_even_if_textually_close() -> None:
    result = _labels("positive", "positively")
    assert result.pairs["AB"].agree is False
    assert result.pairs["AB"].deterministic_conflicts == ("CLASSIFICATION_LABEL_MISMATCH",)
    assert result.pairs["AB"].similarity_milli == 0


# Structured JSON


def test_equivalent_json_with_reordered_keys_and_equivalent_scalars_agrees() -> None:
    left = {"amount": "12.50", "currency": "EUR", "paid": True, "date": "2026-03-05", "weight": "1 kg"}
    right = {"weight": "1000 g", "date": "05/03/2026", "paid": "true", "currency": "eur", "amount": 12.5}
    result = _structured(left, right)
    assert result.pairs["AB"].deterministic_conflicts == ()
    assert result.agreement("AB") is True
    assert result.pairs["AB"].similarity_milli == 1000


def test_extra_keys_are_allowed_but_shared_values_must_match() -> None:
    assert _structured({"a": 1, "b": 2}, {"a": 1}).agreement("AB") is True
    contradicted = _structured({"a": 1, "b": 2}, {"a": 1, "b": 3, "c": 4})
    assert contradicted.pairs["AB"].deterministic_conflicts == ("STRUCTURED_VALUE_MISMATCH:$.b",)
    assert contradicted.agreement("AB") is False


def test_objects_with_no_shared_field_never_agree() -> None:
    result = _structured({"a": 1}, {"b": 1})
    assert result.pairs["AB"].deterministic_conflicts == ("STRUCTURED_NO_SHARED_FIELDS",)
    assert result.agreement("AB") is False


def test_required_fields_must_be_present_and_equal() -> None:
    left = {"total": 120, "currency": "EUR", "note": "paid"}
    missing = _structured(left, {"currency": "EUR", "note": "paid"}, required=("total", "currency"))
    assert missing.pairs["AB"].deterministic_conflicts == ("REQUIRED_FIELD_MISSING:total",)
    assert missing.agreement("AB") is False
    different = _structured(left, {"total": 210, "currency": "EUR"}, required=("total",))
    assert different.pairs["AB"].deterministic_conflicts == ("STRUCTURED_VALUE_MISMATCH:$.total",)
    equal = _structured(left, {"total": "120.0", "currency": "eur"}, required=("total", "currency"))
    assert equal.agreement("AB") is True


def test_nested_required_fields_and_type_mismatches() -> None:
    left = {"customer": {"id": "C-7"}, "lines": [1, 2]}
    nested_ok = _structured(left, {"customer": {"id": "c-7", "name": "x"}}, required=("customer.id",))
    assert nested_ok.agreement("AB") is True
    typed = _structured(left, {"customer": "C-7"})
    assert "STRUCTURED_TYPE_MISMATCH:$.customer" in typed.pairs["AB"].deterministic_conflicts
    arrays = _structured({"lines": [1, 2]}, {"lines": [1, 2, 3], "x": 1}, third={"lines": [1, 2], "x": 1})
    assert arrays.pairs["AB"].deterministic_conflicts == ("STRUCTURED_ARRAY_LENGTH_MISMATCH:$.lines",)


# Three-worker pair matrix


def test_three_slot_pair_matrix_is_reported_per_pair() -> None:
    result = _free(A=PARIS[0], B=PARIS[1], C=BERLIN)
    assert {key: value.agree for key, value in result.pairs.items()} == {"AB": True, "AC": False, "BC": False}
