from __future__ import annotations

import dataclasses

import pytest

from edgemint.consensus.config import (
    config_from_snapshot,
    load_config,
    snapshot_sha256,
    validate_config,
)
from edgemint.consensus.errors import ConsensusError


def test_shipped_policy_is_disabled_three_workers_and_no_real_settlement() -> None:
    config = load_config(environ={})
    assert config.enabled is False
    assert config.worker_count == config.maximum_worker_count == 3
    assert config.minimum_agreement_count == 2
    assert config.maximum_rounds == 1
    assert config.enable_worker_expansion is False
    assert config.enable_worker_replacement is False
    assert config.enable_real_token_settlement is False
    assert config.settlement_policy == "intent_only"
    assert config.threshold_status == "experimental"
    assert config.similarity_threshold_milli == 850
    assert (config.jaccard_weight_milli, config.levenshtein_weight_milli) == (600, 400)
    assert config.comparison_algorithm == "lexical-jaccard-levenshtein-v1"
    assert config.maximum_comparison_chars == 10_000
    assert config.comparison_time_budget_ms == 2000


def test_policy_and_snapshot_contain_no_machine_learning_settings() -> None:
    config = load_config(environ={})
    snapshot_text = str(config.snapshot()).lower()
    for word in ("embedding", "nli", "transformer", "torch", "huggingface", "gpu", "model"):
        assert word not in snapshot_text, word


def test_token_precision_comes_from_the_economy_policy() -> None:
    config = load_config(environ={})
    assert config.atomic_units_per_token == 10_000
    assert config.task_cost_atomic == 400_000
    assert config.worker_reward_atomic == 100_000
    assert config.full_treasury_atomic == 100_000
    assert config.majority_treasury_atomic == 200_000


def test_environment_flag_enables_without_changing_invariants() -> None:
    config = load_config(environ={"EDGEMINT_CONSENSUS_ENABLED": "true"})
    assert config.enabled is True
    assert config.worker_count == 3


@pytest.mark.parametrize(
    ("override", "code"),
    [
        ({"workerCount": 5}, "CONSENSUS_WORKER_COUNT_FIXED_AT_THREE"),
        ({"maximumWorkerCount": 7}, "CONSENSUS_WORKER_COUNT_FIXED_AT_THREE"),
        ({"workerCount": 2}, "CONSENSUS_WORKER_COUNT_FIXED_AT_THREE"),
        ({"minimumAgreementCount": 1}, "CONSENSUS_MINIMUM_AGREEMENT_FIXED_AT_TWO"),
        ({"maximumRounds": 2}, "CONSENSUS_SINGLE_ROUND_ONLY"),
        ({"enableWorkerExpansion": True}, "CONSENSUS_WORKER_EXPANSION_FORBIDDEN"),
        ({"enableWorkerReplacement": True}, "CONSENSUS_WORKER_EXPANSION_FORBIDDEN"),
        ({"enableRealTokenSettlement": True}, "CONSENSUS_REAL_SETTLEMENT_NOT_APPROVED"),
        ({"requireIndependentOwners": False}, "CONSENSUS_INDEPENDENT_OWNERS_REQUIRED"),
        ({"taskCostTokens": 50}, "CONSENSUS_TASK_COST_FIXED_AT_40"),
        ({"workerRewardTokens": 11}, "CONSENSUS_FULL_SPLIT_NOT_CONSERVED"),
        ({"similarityThresholdMilli": 1001}, "CONSENSUS_THRESHOLD_INVALID"),
        ({"similarityThresholdMilli": 0.85}, "CONSENSUS_THRESHOLD_INVALID"),
        ({"taskRequiredFields": {"text.direct": ["amount"]}}, "CONSENSUS_POLICY_INVALID"),
        ({"taskTypeStrategies": {"image.generate": "pixels"}}, "CONSENSUS_POLICY_INVALID"),
    ],
)
def test_c29_configuration_cannot_weaken_the_mvp_invariants(override: dict, code: str) -> None:
    with pytest.raises(ConsensusError) as raised:
        load_config(environ={}, overrides=override)
    assert raised.value.code == code


def test_c29_direct_dataclass_mutation_is_also_rejected() -> None:
    config = load_config(environ={})
    with pytest.raises(ConsensusError, match="CONSENSUS_WORKER_COUNT_FIXED_AT_THREE"):
        validate_config(dataclasses.replace(config, worker_count=9))


def _comparison(**changes: object) -> dict:
    base = {
        "algorithm": "lexical-jaccard-levenshtein-v1",
        "normalizationVersion": "lexical-norm-1",
        "jaccardWeightMilli": 600,
        "levenshteinWeightMilli": 400,
        "maximumComparisonChars": 10_000,
        "comparisonTimeBudgetMs": 2000,
    }
    return base | changes


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"jaccardWeightMilli": 500}, "CONSENSUS_COMPARISON_WEIGHTS_MUST_SUM_TO_1000"),
        ({"jaccardWeightMilli": 1001, "levenshteinWeightMilli": -1}, "CONSENSUS_THRESHOLD_INVALID"),
        ({"jaccardWeightMilli": 0.6}, "CONSENSUS_THRESHOLD_INVALID"),
        ({"algorithm": "sentence-transformers"}, "CONSENSUS_COMPARISON_ALGORITHM_UNSUPPORTED"),
        ({"normalizationVersion": "unknown"}, "CONSENSUS_NORMALIZATION_VERSION_UNSUPPORTED"),
        ({"maximumComparisonChars": 0}, "CONSENSUS_COMPARISON_LIMIT_INVALID"),
        ({"maximumComparisonChars": 10**7}, "CONSENSUS_COMPARISON_LIMIT_INVALID"),
        ({"comparisonTimeBudgetMs": 0}, "CONSENSUS_COMPARISON_LIMIT_INVALID"),
    ],
)
def test_comparison_settings_are_validated(changes: dict, code: str) -> None:
    with pytest.raises(ConsensusError) as raised:
        load_config(environ={}, overrides={"comparison": _comparison(**changes)})
    assert raised.value.code == code


def test_comparison_weights_and_threshold_are_configurable() -> None:
    config = load_config(
        environ={},
        overrides={
            "similarityThresholdMilli": 900,
            "comparison": _comparison(jaccardWeightMilli=300, levenshteinWeightMilli=700),
        },
    )
    params = config.similarity_params()
    assert (params.jaccard_weight_milli, params.levenshtein_weight_milli, params.threshold_milli) == (300, 700, 900)


def test_required_fields_are_only_allowed_for_structured_task_types() -> None:
    config = load_config(
        environ={},
        overrides={
            "taskTypeStrategies": {"text.direct": "free_text", "invoice.extract": "structured_json"},
            "taskRequiredFields": {"invoice.extract": ["total", "currency"]},
        },
    )
    assert config.required_fields("invoice.extract") == ("total", "currency")
    assert config.required_fields("text.direct") == ()
    assert config_from_snapshot(config.snapshot()) == config


def test_retry_limits_must_stay_bounded() -> None:
    with pytest.raises(ConsensusError, match="CONSENSUS_RETRY_LIMIT_UNBOUNDED"):
        load_config(environ={}, overrides={"retries": {"maximumComparisonAttempts": 50, "maximumSettlementAttempts": 3}})


def test_snapshot_round_trips_and_hash_is_stable() -> None:
    config = load_config(environ={})
    snapshot = config.snapshot()
    rebuilt = config_from_snapshot(snapshot)
    assert rebuilt == config
    assert snapshot_sha256(rebuilt.snapshot()) == config.snapshot_sha256()
    assert snapshot["algorithmVersion"] == "fibonai-mvp-consensus-2"


def test_tampered_snapshot_is_rejected() -> None:
    snapshot = load_config(environ={}).snapshot()
    snapshot["worker_count"] = 5
    with pytest.raises(ConsensusError):
        config_from_snapshot(snapshot)


def test_snapshot_from_the_model_based_design_is_rejected_not_guessed() -> None:
    snapshot = load_config(environ={}).snapshot()
    for key in ("comparison_algorithm", "jaccard_weight_milli"):
        del snapshot[key]
    snapshot["embedding_model"] = {"id": "x"}
    with pytest.raises(ConsensusError, match="CONSENSUS_SNAPSHOT_INCOMPATIBLE"):
        config_from_snapshot(snapshot)


def test_consensus_package_imports_no_ml_framework_and_no_network_client() -> None:
    """The backend consensus path must stay free of models and of network access for comparison."""
    import ast
    from pathlib import Path

    import edgemint.consensus as package

    forbidden_everywhere = {
        "torch", "tensorflow", "transformers", "sentence_transformers", "huggingface_hub", "onnxruntime",
        "numpy", "scipy", "sklearn", "openai", "anthropic", "faiss", "spacy", "nltk",
    }
    comparison_modules = {"similarity.py", "deterministic_checks.py", "agreement.py", "validation.py"}
    forbidden_for_comparison = {"httpx", "requests", "urllib", "socket", "aiohttp", "http", "ssl", "subprocess"}
    root = Path(package.__file__).parent
    assert not (root / "ml").exists()
    for path in root.glob("*.py"):
        imported: set[str] = set()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert not imported & forbidden_everywhere, (path.name, imported & forbidden_everywhere)
        if path.name in comparison_modules:
            assert not imported & forbidden_for_comparison, (path.name, imported & forbidden_for_comparison)


def test_pyproject_declares_no_ml_dependency() -> None:
    from pathlib import Path

    text = (Path(__file__).resolve().parents[2] / "pyproject.toml").read_text(encoding="utf-8").lower()
    for word in ("torch", "sentence-transformers", "transformers", "huggingface", "onnxruntime", "tensorflow"):
        assert word not in text, word
