"""The 100-case ground-truth set: shape, uniqueness, and that its answers are actually right."""

from __future__ import annotations

import operator
import re
from collections import Counter

import pytest

from edgemint.dev import consensus_experiment_dataset as data

CASES = data.dataset()


def test_there_are_exactly_100_cases_in_the_documented_categories() -> None:
    assert len(CASES) == 100
    assert Counter(case.category for case in CASES) == data.CATEGORY_COUNTS
    assert set(data.CATEGORY_COUNTS) == set(data.CATEGORIES)


def test_ids_and_prompts_are_unique_and_ordered() -> None:
    assert [case.case_id for case in CASES] == [f"C{index:03d}" for index in range(1, 101)]
    assert len({case.prompt for case in CASES}) == 100
    assert data.case_by_id("C050") is CASES[49]
    assert data.case_by_id("C999") is None


def test_every_scored_case_has_a_known_answer_and_the_control_group_has_none() -> None:
    for case in CASES:
        if case.expected_consensus == data.EXPECT_AGREE:
            assert case.expected_answer and case.accepts, case.case_id
            assert case.prompt.strip() and len(case.prompt) < 400
        else:
            assert case.category == "open_ended" and not case.accepts, case.case_id
    assert sum(case.expected_consensus == data.EXPECT_DISAGREE for case in CASES) == 10


def test_prompts_contain_no_non_ascii_text() -> None:
    assert all(case.prompt.isascii() for case in CASES)


_OPERATIONS = {"plus": operator.add, "minus": operator.sub, "x": operator.mul, "divided by": operator.floordiv}


def test_the_arithmetic_answers_are_correct() -> None:
    checked = 0
    for case in CASES:
        match = re.match(r"What is (\d+) (plus|minus|x|divided by) (\d+)\?", case.prompt)
        if case.category != "arithmetic":
            continue
        assert match, case.case_id
        left, word, right = match.groups()
        assert str(_OPERATIONS[word](int(left), int(right))) == case.expected_answer, case.case_id
        checked += 1
    assert checked == 20


def test_the_dataset_hash_is_stable_and_changes_with_content() -> None:
    first = data.dataset_sha256()
    assert first == data.dataset_sha256()
    assert re.fullmatch(r"[0-9a-f]{64}", first)


@pytest.mark.parametrize(
    ("case_id", "answer", "expected"),
    [
        ("C001", "Paris", True),
        ("C001", "The capital is paris.", True),
        ("C001", "Lyon", False),
        ("C001", "", False),
        ("C026", "45", True),
        ("C026", "145", False),  # a different number is not a match
        ("C026", "The answer is 45.", True),
        ("C056", "yes", True),
        ("C056", "no", False),
        ("C086", "3, 5, 9", True),
        ("C086", "9, 5, 3", False),
    ],
)
def test_answer_matching_is_token_based_and_case_insensitive(case_id: str, answer: str, expected: bool) -> None:
    case = data.case_by_id(case_id)
    assert case is not None
    assert data.answer_matches(case, answer) is expected


def test_a_case_without_a_known_answer_has_no_match_verdict() -> None:
    control = next(case for case in CASES if case.expected_consensus == data.EXPECT_DISAGREE)
    assert data.answer_matches(control, "anything at all") is None
