from __future__ import annotations

import pytest

from edgemint.consensus.deterministic_checks import (
    compare_free_text,
    compare_labels,
    compare_structured,
    extract_facts,
    normalize_label,
    stem,
)


def test_c23_contradictory_numbers_conflict() -> None:
    result = compare_free_text("The invoice total is 1,250 EUR.", "The invoice total is 1,520 EUR.")
    assert "QUANTITY_MISMATCH" in result.conflicts
    plain = compare_free_text("They counted 1,250 votes.", "They counted 1,520 votes.")
    assert plain.conflicts == ("NUMERIC_VALUE_MISMATCH",)


def test_equal_numbers_in_different_formats_do_not_conflict() -> None:
    assert compare_free_text("Total: 1,250.00 EUR", "The total is 1250 EUR").passed
    assert compare_free_text("Total: 1,250.00 EUR", "The total is 1.250,00 EUR").passed
    assert compare_free_text("Total: 1,520.00 EUR", "The total is 1.250,00 EUR").conflicts == ("QUANTITY_MISMATCH",)


def test_decimal_comma_is_not_read_as_a_thousands_separator() -> None:
    assert compare_free_text("The ratio is 3,5 to one.", "The ratio is 35 to one.").conflicts == ("NUMERIC_VALUE_MISMATCH",)
    assert compare_free_text("The ratio is 3,5 to one.", "The ratio is 3.5 to one.").passed


def test_persian_digits_are_normalized() -> None:
    assert compare_free_text("\u062c\u0645\u0639\u06cc\u062a \u06f1\u06f2\u06f0\u06f0 \u0646\u0641\u0631 \u0627\u0633\u062a", "The population is 1200").passed
    assert not compare_free_text(
        "\u062c\u0645\u0639\u06cc\u062a \u06f1\u06f2\u06f0\u06f0 \u0646\u0641\u0631 \u0627\u0633\u062a",
        "\u062c\u0645\u0639\u06cc\u062a \u06f1\u06f3\u06f0\u06f0 \u0646\u0641\u0631 \u0627\u0633\u062a",
    ).passed


def test_number_words_match_digits() -> None:
    assert compare_free_text("There are three moons.", "There are 3 moons.").passed


def test_tens_words_match_digits_calibration_en_para_03() -> None:
    left = "The contract can be cancelled with thirty days of written notice."
    right = "Either party may end the contract by giving 30 days' notice in writing."
    assert compare_free_text(left, right).passed
    assert compare_free_text("\u0645\u0647\u0644\u062a \u0633\u06cc \u0631\u0648\u0632 \u0627\u0633\u062a", "\u0645\u0647\u0644\u062a 30 \u0631\u0648\u0632 \u0627\u0633\u062a").passed


def test_extra_non_conflicting_numbers_dates_and_identifiers_are_allowed() -> None:
    assert compare_free_text("It weighs 5 kg.", "It weighs 5 kg and ships on 2026-03-05.").passed
    assert compare_free_text("Order ORD-2041 shipped.", "Order ORD-2041 shipped on 2026-03-05 in box BX-1234.").passed
    assert compare_free_text("They counted 7 votes.", "They counted 7 votes in 3 rounds.").passed
    assert not compare_free_text("They counted 7 votes in 3 rounds.", "They counted 7 votes in 4 rounds.").passed


def test_unit_mismatch_conflicts() -> None:
    assert compare_free_text("It weighs 5 kg.", "It weighs 5 g.").conflicts == ("UNIT_MISMATCH",)
    assert compare_free_text("It costs 5 dollars.", "It costs 5 euros.").conflicts == ("UNIT_MISMATCH",)
    assert compare_free_text("It costs $5.", "It costs 5 euros.").conflicts == ("UNIT_MISMATCH",)


def test_units_are_converted_before_comparison() -> None:
    assert compare_free_text("It weighs 1 kg.", "It weighs 1000 g.").passed
    assert compare_free_text("The road is 2.5 km long.", "The road is 2500 meters long.").passed
    assert compare_free_text("It takes 2 hours.", "It takes 120 minutes.").passed
    assert compare_free_text("It takes 2 hours.", "It takes 150 minutes.").conflicts == ("QUANTITY_MISMATCH",)
    assert compare_free_text("Price 100 toman", "Price 1000 rial").passed
    assert compare_free_text("A 20% discount", "A 20 percent discount").passed
    assert compare_free_text("A 20% discount", "A 25% discount").conflicts == ("QUANTITY_MISMATCH",)


def test_dates_are_compared_after_normalization() -> None:
    assert compare_free_text("Signed on 2024-03-05.", "Signed 05/03/2024.").passed
    assert "DATE_MISMATCH" in compare_free_text("Signed on 2024-03-05.", "Signed on 2024-03-06.").conflicts


def test_times_are_compared_with_am_pm_normalization() -> None:
    assert compare_free_text("Departs at 14:30.", "Departs at 2:30 pm.").passed
    # A bare hour is a time when am/pm follows it.
    assert compare_free_text("The shop closes at 5 pm.", "The shop closes at 17:00.").passed
    assert compare_free_text("The shop closes at 5 pm.", "The shop closes at 5pm.").passed
    assert compare_free_text("The shop closes at 5 pm.", "The shop closes at 5 am.").conflicts == ("TIME_MISMATCH",)
    assert compare_free_text("Opens at 12 am.", "Opens at 00:00.").passed
    # A number with no am/pm is still a plain number, not a time.
    assert compare_free_text("Room 5 is free.", "Room 6 is free.").conflicts == ("NUMERIC_VALUE_MISMATCH",)
    assert compare_free_text("Departs at 14:30.", "Departs at 14:45.").conflicts == ("TIME_MISMATCH",)


def test_boolean_answers_conflict() -> None:
    assert "BOOLEAN_MISMATCH" in compare_free_text("Yes, it is allowed.", "No, it is allowed.").conflicts
    assert "BOOLEAN_MISMATCH" in compare_free_text(
        "\u0628\u0644\u0647\u060c \u0645\u062c\u0627\u0632 \u0627\u0633\u062a.",
        "\u062e\u06cc\u0631\u060c \u0645\u062c\u0627\u0632 \u0627\u0633\u062a.",
    ).conflicts


def test_identifiers_conflict() -> None:
    assert "IDENTIFIER_MISMATCH" in compare_free_text("Order ORD-2041 shipped.", "Order ORD-2014 shipped.").conflicts
    assert compare_free_text("Order ORD-2041 shipped.", "Order ord-2041 shipped.").passed


# Negation


def test_negation_conflicts_with_the_affirmative_statement() -> None:
    assert compare_free_text("The medication is safe for children.", "The medication is not safe for children.").conflicts == (
        "NEGATION_MISMATCH",
    )
    assert compare_free_text("The API supports pagination.", "The API does not support pagination.").conflicts == (
        "NEGATION_MISMATCH",
    )
    assert compare_free_text("Refunds are available.", "Refunds are never available.").conflicts == ("NEGATION_MISMATCH",)
    assert compare_free_text("The service works.", "The service doesn't work.").conflicts == ("NEGATION_MISMATCH",)
    assert compare_free_text("Refunds are paid in France.", "No refunds are paid in France.").conflicts == (
        "NEGATION_MISMATCH",
    )
    assert compare_free_text("Paris is in France.", "No refunds are paid in France.").passed  # unrelated statements


def test_persian_negation_forward_and_backward_markers() -> None:
    goes = "\u0627\u0648 \u0628\u0647 \u0645\u062f\u0631\u0633\u0647 \u0645\u06cc\u200c\u0631\u0648\u062f"  # he goes to school
    does_not_go = "\u0627\u0648 \u0628\u0647 \u0645\u062f\u0631\u0633\u0647 \u0646\u0645\u06cc\u200c\u0631\u0648\u062f"  # he does not go
    assert compare_free_text(goes, does_not_go).conflicts == ("NEGATION_MISMATCH",)
    correct = "\u0627\u06cc\u0646 \u062f\u0631\u0633\u062a \u0627\u0633\u062a"  # this is correct
    not_correct = "\u0627\u06cc\u0646 \u062f\u0631\u0633\u062a \u0646\u06cc\u0633\u062a"  # this is not correct
    assert "NEGATION_MISMATCH" in compare_free_text(correct, not_correct).conflicts


def test_negation_words_are_never_dropped_as_stop_words() -> None:
    facts = extract_facts("It is not allowed and never safe")
    assert "allow" in facts.negated or "allowed" in facts.negated
    assert "not" not in facts.affirmed and "never" not in facts.affirmed


def test_negated_aside_is_an_extra_detail_not_a_conflict() -> None:
    assert compare_free_text(
        "Paris is the capital of France.",
        "Paris is the capital of France. It is not the largest city in Europe.",
    ).passed


def test_matching_negations_agree() -> None:
    assert compare_free_text("The drug is not safe for children.", "The drug isn't safe for children.").passed


def test_negated_alternative_wording_is_not_a_conflict() -> None:
    assert compare_free_text("The shop is closed on Sunday.", "The shop is not open on Sunday.").passed


def test_antonyms_conflict_only_when_each_side_affirms_one_of_them() -> None:
    assert compare_free_text("The store is open on Sundays.", "The store is closed on Sundays.").conflicts == ("ANTONYM_CONFLICT",)
    assert compare_free_text("The cost is more than 5 dollars.", "The cost is less than 5 dollars.").conflicts == (
        "ANTONYM_CONFLICT",
    )
    assert compare_free_text("Entry is allowed.", "Entry is prohibited.").conflicts == ("ANTONYM_CONFLICT",)
    assert compare_free_text("Entry is allowed and not prohibited.", "Entry is allowed.").passed


def test_stem_is_crude_but_consistent_between_inflections() -> None:
    assert stem("supports") == stem("supported") == stem("support") == "support"
    assert stem("closed") == stem("closes") == stem("close")
    assert stem("\u067e\u0627\u0631\u06cc\u0633") == "\u067e\u0627\u0631\u06cc\u0633"


# Labels and structure


def test_labels_compare_case_whitespace_and_punctuation_insensitively() -> None:
    assert compare_labels(" Positive ", "positive").passed
    assert compare_labels("Very-Positive.", "very positive").passed
    assert not compare_labels("positive", "negative").passed
    assert not compare_labels("positive", "not positive").passed
    assert normalize_label("  POSITIVE!! ") == "positive"


def test_shared_structured_fields_are_critical_but_extra_fields_are_not() -> None:
    assert compare_structured({"amount": "12.50", "currency": "EUR"}, {"currency": "eur", "amount": 12.5}).passed
    result = compare_structured({"amount": 12.5, "currency": "EUR"}, {"amount": 13, "currency": "EUR"})
    assert result.conflicts == ("STRUCTURED_VALUE_MISMATCH:$.amount",)
    assert compare_structured({"a": 1}, {"a": 1, "b": 2}).passed


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ({"ok": True}, {"ok": "true"}),
        ({"when": "2026-03-05"}, {"when": "05/03/2026"}),
        ({"size": "2 km"}, {"size": "2000 m"}),
        ({"n": 1.0}, {"n": "1"}),
        ({"label": "Positive"}, {"label": " positive. "}),
    ],
)
def test_structured_scalars_are_canonicalized(left: dict, right: dict) -> None:
    assert compare_structured(left, right).passed


@pytest.mark.parametrize(
    ("left", "right"),
    [({"ok": True}, {"ok": False}), ({"n": 1}, {"n": 2}), ({"n": None}, {"n": 0}), ({"ok": True}, {"ok": "yes"})],
)
def test_structured_scalar_differences_conflict(left: dict, right: dict) -> None:
    assert not compare_structured(left, right).passed


def test_negation_word_is_not_parsed_as_a_number() -> None:
    assert extract_facts("\u0646\u0647\u060c \u0627\u06cc\u0646 \u062f\u0631\u0633\u062a \u0646\u06cc\u0633\u062a").numbers == frozenset()
