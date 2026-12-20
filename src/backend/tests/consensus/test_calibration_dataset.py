"""The labeled pair set and the benchmark tool that reads it.

The labels are hand-written. These tests protect the dataset's shape and the arithmetic of the
report; they do not claim semantic accuracy.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[4]
TOOL = ROOT / "tools" / "consensus_calibration.py"


@pytest.fixture(scope="module")
def tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("consensus_calibration_tool", TOOL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def pairs(tool: ModuleType) -> list[dict]:
    return tool.load_pairs()


def test_dataset_is_well_formed(pairs: list[dict]) -> None:
    assert len(pairs) >= 100
    assert len({pair["id"] for pair in pairs}) == len(pairs)
    for pair in pairs:
        assert pair["strategy"] in {"free_text", "classification", "structured_json"}, pair["id"]
        assert isinstance(pair["agree"], bool) and isinstance(pair["contradiction"], bool)
        assert not (pair["agree"] and pair["contradiction"]), pair["id"]
        assert pair["left"].strip() and pair["right"].strip()
        if pair["strategy"] == "structured_json":
            json.loads(pair["left"])
            json.loads(pair["right"])
    assert {"en", "fa"} <= {pair["lang"] for pair in pairs}
    assert {"free_text", "classification", "structured_json"} <= {pair["strategy"] for pair in pairs}


def test_confusion_and_percentile_arithmetic(tool: ModuleType) -> None:
    result = tool.confusion([True, True, False, False, True], [True, False, False, True, True])
    assert (result["agreedCorrectly"], result["falseAgreements"]) == (2, 1)
    assert (result["falseDisagreements"], result["disagreedCorrectly"]) == (1, 1)
    assert result["precision"] == pytest.approx(0.6667, abs=1e-4)
    assert result["recall"] == pytest.approx(0.6667, abs=1e-4)
    assert result["falseAgreementRate"] == 0.5 and result["falseDisagreementRate"] == pytest.approx(0.3333, abs=1e-4)
    ordered = [float(value) for value in range(1, 101)]
    assert tool.percentile(ordered, 0.50) == 50.0
    assert tool.percentile(ordered, 0.95) == 95.0
    assert tool.percentile([7.0], 0.95) == 7.0 and tool.percentile([], 0.5) == 0.0


def test_rule_detectable_contradictions_are_never_accepted_as_agreement(tool: ModuleType, pairs: list[dict]) -> None:
    from edgemint.consensus.similarity import LexicalComparator

    comparator = LexicalComparator(tool.policy_parameters())
    accepted = {
        pair["id"]
        for pair in pairs
        if pair["contradiction"] and tool.evaluate_one(pair, comparator)["agree"]
    }
    # KNOWN LIMITATION, pinned so a change is noticed: role swaps keep every token, number and word.
    assert accepted == {"en-adv-02", "fa-adv-01", "fa-adv-02"}
    protected = {"negation", "boolean", "numeric_contradiction", "classification"}
    assert not {pair["id"] for pair in pairs if pair["category"] in protected} & accepted


def test_report_never_claims_semantic_accuracy(tool: ModuleType) -> None:
    assert "Not semantic accuracy" in tool.LABEL_NOTE
