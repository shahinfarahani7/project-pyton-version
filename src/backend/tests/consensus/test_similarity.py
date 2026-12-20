"""Lexical normalization, Jaccard, Levenshtein and the weighted formula, with no model anywhere.

Persian and Arabic text is written as escapes so this file stays within LANGUAGE-POLICY.md
for backend sources; the characters they stand for are named in the comments.
"""

from __future__ import annotations

import random
import time

import pytest

from edgemint.consensus.similarity import (
    ComparisonEmpty,
    ComparisonTooLong,
    ComparisonUnavailable,
    LexicalComparator,
    SimilarityParams,
    canonical_number,
    fold_characters,
    jaccard_milli,
    levenshtein_distance,
    levenshtein_distance_reference,
    levenshtein_milli,
    normalize,
)

PARAMS = SimilarityParams(
    jaccard_weight_milli=600,
    levenshtein_weight_milli=400,
    threshold_milli=850,
    maximum_chars=10_000,
    time_budget_ms=2000,
)


def comparator(**changes: int) -> LexicalComparator:
    values = {
        "jaccard_weight_milli": 600,
        "levenshtein_weight_milli": 400,
        "threshold_milli": 850,
        "maximum_chars": 10_000,
        "time_budget_ms": 2000,
    } | changes
    return LexicalComparator(SimilarityParams(**values))


# Normalization


def test_case_whitespace_and_safe_punctuation_do_not_change_the_normal_form() -> None:
    assert normalize("  The   CAPITAL of France is Paris!\n").text == normalize("the capital of france is paris").text
    assert normalize("Paris, France.").tokens == ("paris", "france")


def test_nfkc_folds_compatibility_characters() -> None:
    # Fullwidth letters and digits, and the "ffi" ligature.
    assert normalize("\uff30\uff41\uff52\uff49\uff53 \uff11\uff12").text == "paris 12"
    assert normalize("o\ufb03ce").text == "office"


def test_persian_and_arabic_letters_and_digits_are_unified() -> None:
    arabic_yeh_kaf = "\u0643\u062a\u0627\u0628 \u064a\u0643"  # Arabic kaf + yeh forms of "book one"
    persian = "\u06a9\u062a\u0627\u0628 \u06cc\u06a9"  # Persian keheh + yeh forms
    assert normalize(arabic_yeh_kaf).text == normalize(persian).text
    assert fold_characters("\u0661\u0662\u0663") == "123"  # Arabic-Indic digits
    assert fold_characters("\u06f4\u06f5\u06f6") == "456"  # Persian digits
    assert normalize("\u06f1\u06f2\u06f0\u06f0 \u0646\u0641\u0631").text == "1200 \u0646\u0641\u0631"


def test_zero_width_non_joiner_tatweel_and_diacritics_do_not_split_equal_words() -> None:
    with_zwnj = "\u0645\u06cc\u200c\u0631\u0648\u062f"  # mi-ravad with ZWNJ
    with_space = "\u0645\u06cc \u0631\u0648\u062f"
    assert normalize(with_zwnj).text == normalize(with_space).text
    assert normalize("\u06a9\u0640\u0640\u062a\u0627\u0628").text == normalize("\u06a9\u062a\u0627\u0628").text
    assert normalize("\u0643\u0650\u062a\u064e\u0627\u0628").text == normalize("\u06a9\u062a\u0627\u0628").text


def test_negation_words_signs_and_decimal_separators_survive_normalization() -> None:
    assert "not" in normalize("The drug is not safe.").tokens
    assert "don't" in normalize("They don\u2019t agree.").tokens
    assert normalize("Change: -5 degrees").tokens == ("change", "-5", "degrees")
    assert normalize("Change: 5 degrees").tokens != normalize("Change: -5 degrees").tokens
    assert normalize("Price 1.5").tokens[-1] == "1.5"
    assert normalize("Price 15").tokens[-1] == "15"
    assert normalize("Price 1.5").tokens != normalize("Price 15").tokens


def test_units_stay_separate_tokens_whether_or_not_a_space_precedes_them() -> None:
    assert normalize("5kg").tokens == normalize("5 kg").tokens == ("5", "kg")
    assert normalize("20%").tokens == normalize("20 %").tokens == ("20", "%")
    assert normalize("$5").tokens == ("$", "5")


def test_structured_tokens_are_not_torn_apart() -> None:
    tokens = normalize("Order ORD-2041 ships 2026-03-05 at 12:30pm").tokens
    assert "ord-2041" in tokens and "2026-03-05" in tokens and "12:30" in tokens and "pm" in tokens


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1,250.00", "1250"),
        ("1250", "1250"),
        ("1,250", "1250"),
        ("1.250,00", "1250"),
        ("3,5", "3.5"),
        ("0,500", "0.5"),
        ("-7.50", "-7.5"),
        ("+4", "4"),
        ("007", "7"),
        ("-0", "0"),
        ("10-20", None),
        ("12:30", None),
        ("1.2.3", None),
        ("abc", None),
    ],
)
def test_canonical_number(raw: str, expected: str | None) -> None:
    assert canonical_number(raw) == expected


def test_numeric_representations_normalize_to_one_form() -> None:
    forms = ["1,250.00 EUR", "1250 EUR", "\u06f1\u06f2\u06f5\u06f0 EUR", "1250.0 eur"]
    assert len({normalize(text).text for text in forms}) == 1


# Jaccard and Levenshtein


def test_jaccard_values() -> None:
    assert jaccard_milli(frozenset("abc"), frozenset("abc")) == 1000
    assert jaccard_milli(frozenset("abc"), frozenset("abd")) == 500
    assert jaccard_milli(frozenset("ab"), frozenset("cd")) == 0
    with pytest.raises(ComparisonEmpty):
        jaccard_milli(frozenset(), frozenset())


def test_levenshtein_known_distances() -> None:
    assert levenshtein_distance("kitten", "sitting") == 3
    assert levenshtein_distance("", "abc") == 3
    assert levenshtein_distance("abc", "") == 3
    assert levenshtein_distance("same", "same") == 0
    assert levenshtein_milli("kitten", "sitting") == (7 - 3) * 1000 // 7


def test_levenshtein_bit_parallel_routine_matches_the_two_row_reference() -> None:
    generator = random.Random(20261219)  # noqa: S311 - reproducible test data, not security
    for alphabet in ("ab", "abcd ", "\u0627\u0628\u067e\u062a "):
        for _ in range(400):
            left = "".join(generator.choice(alphabet) for _ in range(generator.randint(0, 40)))
            right = "".join(generator.choice(alphabet) for _ in range(generator.randint(0, 40)))
            assert levenshtein_distance(left, right) == levenshtein_distance_reference(left, right), (left, right)
    long_left = "".join(generator.choice("abc ") for _ in range(300))
    long_right = "".join(generator.choice("abc ") for _ in range(280))
    assert levenshtein_distance(long_left, long_right) == levenshtein_distance_reference(long_left, long_right)


def test_levenshtein_is_symmetric() -> None:
    assert levenshtein_distance("flaw", "lawn") == levenshtein_distance("lawn", "flaw") == 2


# Weighted formula


def test_identical_normalized_text_is_an_exact_match() -> None:
    score = comparator().similarity("The capital of France is Paris.", "the  capital of FRANCE is Paris")
    assert (score.jaccard_milli, score.levenshtein_milli, score.final_milli, score.exact_match) == (
        1000,
        1000,
        1000,
        True,
    )


def test_final_similarity_is_the_integer_weighted_sum() -> None:
    left = "The capital of France is Paris."
    right = "The capital of France is indeed Paris."
    score = comparator().similarity(left, right)
    assert score.exact_match is False
    assert score.final_milli == (600 * score.jaccard_milli + 400 * score.levenshtein_milli) // 1000
    assert (score.jaccard_milli, score.levenshtein_milli, score.final_milli) == (857, 810, 838)


def test_weights_are_configurable_and_change_the_score() -> None:
    left, right = "Paris is the capital of France.", "The capital of France is Paris."
    default = comparator().similarity(left, right)
    only_jaccard = comparator(jaccard_weight_milli=1000, levenshtein_weight_milli=0).similarity(left, right)
    only_edit = comparator(jaccard_weight_milli=0, levenshtein_weight_milli=1000).similarity(left, right)
    assert only_jaccard.final_milli == 1000  # same words, different order
    assert only_edit.final_milli == only_edit.levenshtein_milli == 400
    assert default.final_milli == 760


def test_threshold_is_configurable() -> None:
    score = comparator().similarity("The capital of France is Paris.", "The capital city of France is Paris.")
    assert score.final_milli == 857
    assert comparator(threshold_milli=850).agrees(score) is True
    assert comparator(threshold_milli=900).agrees(score) is False


def test_minor_spelling_difference_in_a_short_sentence_falls_below_the_experimental_threshold() -> None:
    """KNOWN LIMITATION: one wrong letter in a six-word sentence costs more than 0.15 of the score."""
    short = comparator().similarity("The capital of France is Paris.", "The capital of France is Pariss.")
    assert short.final_milli == 815 and comparator().agrees(short) is False
    longer_left = "The capital city of France is Paris, located on the Seine river in the north of the country."
    longer_right = longer_left.replace("Seine", "Seinne")
    long_score = comparator().similarity(longer_left, longer_right)
    assert long_score.final_milli >= 850


# Bounds and failures


def test_text_beyond_the_character_limit_is_rejected_never_truncated() -> None:
    small = comparator(maximum_chars=20)
    with pytest.raises(ComparisonTooLong):
        small.similarity("short", "x" * 21)
    with pytest.raises(ComparisonTooLong):
        small.normalize("y" * 21)


def test_expansion_during_folding_cannot_slip_past_the_limit() -> None:
    small = comparator(maximum_chars=20)
    # Ten ligatures are ten characters raw and thirty after NFKC.
    with pytest.raises(ComparisonTooLong):
        small.normalize("\ufb03" * 10)


@pytest.mark.parametrize("text", ["", "   ", "!!! ... ???", "\u200c\u200c"])
def test_text_with_nothing_comparable_is_rejected(text: str) -> None:
    with pytest.raises(ComparisonEmpty):
        comparator().normalize(text)


def test_time_budget_exhaustion_is_a_comparison_failure_not_a_score() -> None:
    ticks = iter(range(0, 10_000_000, 1))

    def fast_forward() -> float:
        return float(next(ticks))

    starved = LexicalComparator(
        SimilarityParams(600, 400, 850, 10_000, 1),  # one millisecond
        clock=fast_forward,
    )
    left = " ".join(f"word{index}" for index in range(900))
    right = " ".join(f"term{index}" for index in range(900))
    with pytest.raises(ComparisonUnavailable) as raised:
        starved.similarity(left, right)
    assert raised.value.code == "COMPARISON_TIME_BUDGET_EXCEEDED"


def test_maximum_length_responses_compare_quickly_and_in_bounded_memory() -> None:
    import tracemalloc

    left = " ".join(f"alpha{index % 97}" for index in range(1400))[:9_990]
    right = " ".join(f"alpha{(index * 7) % 101}" for index in range(1400))[:9_990]
    tracemalloc.start()
    started = time.perf_counter()
    score = comparator().similarity(left, right)
    elapsed = time.perf_counter() - started
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert 0 <= score.final_milli <= 1000
    assert elapsed < 1.5
    assert peak < 32 * 1024 * 1024


def test_descriptor_records_the_algorithm_weights_and_no_models() -> None:
    descriptor = PARAMS.descriptor()
    assert descriptor["algorithm"] == "lexical-jaccard-levenshtein-v1"
    assert descriptor["jaccardWeightMilli"] == 600 and descriptor["levenshteinWeightMilli"] == 400
    assert descriptor["thresholdMilli"] == 850
    assert descriptor["mlModels"] == []
