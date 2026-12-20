"""Consensus policy loading and validation.

The three-worker count, single round and disabled expansion are MVP business
invariants. Validation rejects any document that tries to change them, and every
session freezes the effective configuration it started with.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from edgemint.consensus.errors import ConsensusError
from edgemint.consensus.similarity import ALGORITHM_ID as COMPARISON_ALGORITHM
from edgemint.consensus.similarity import NORMALIZATION_VERSION, SimilarityParams

ALGORITHM_VERSION = "fibonai-mvp-consensus-2"
FIXED_WORKER_COUNT = 3
MINIMUM_AGREEMENT_COUNT = 2
MAXIMUM_ROUNDS = 1
SLOTS: tuple[str, str, str] = ("A", "B", "C")
PAIRS: tuple[tuple[str, str], ...] = (("A", "B"), ("A", "C"), ("B", "C"))

STRATEGY_KINDS = frozenset({"free_text", "classification", "structured_json"})
HOLD_OR_REFUND = frozenset({"hold_pending_approval", "refund_customer"})
TIE_BREAKS = frozenset({"lowest_slot", "earliest_valid_receipt"})
ENABLED_ENV = "EDGEMINT_CONSENSUS_ENABLED"


@dataclass(frozen=True, slots=True)
class ConsensusConfig:
    policy_version: str
    enabled: bool
    worker_count: int
    maximum_worker_count: int
    minimum_agreement_count: int
    maximum_rounds: int
    enable_worker_expansion: bool
    enable_worker_replacement: bool
    similarity_threshold_milli: int
    threshold_status: str
    comparison_algorithm: str
    normalization_version: str
    jaccard_weight_milli: int
    levenshtein_weight_milli: int
    maximum_comparison_chars: int
    comparison_time_budget_ms: int
    task_cost_tokens: int
    worker_reward_tokens: int
    full_consensus_treasury_tokens: int
    majority_consensus_treasury_tokens: int
    require_independent_owners: bool
    enable_reference_tasks: bool
    enable_reputation_updates: bool
    enable_real_token_settlement: bool
    selection_seconds: int
    response_seconds: int
    session_expiration_seconds: int
    evaluation_lease_seconds: int
    maximum_comparison_attempts: int
    maximum_settlement_attempts: int
    minimum_trust_bps: int
    heartbeat_max_age_seconds: int
    response_minimum_chars: int
    response_maximum_chars: int
    task_type_strategies: dict[str, str] = field(hash=False)
    task_required_fields: dict[str, tuple[str, ...]] = field(hash=False)
    supported_languages: tuple[str, ...]
    majority_tie_break: str
    treasury_account_id: str
    settlement_policy: str
    no_consensus_policy: str
    execution_failure_policy: str
    cancellation_policy: str
    reference_task_funding: str
    atomic_units_per_token: int

    @property
    def task_cost_atomic(self) -> int:
        return self.task_cost_tokens * self.atomic_units_per_token

    @property
    def worker_reward_atomic(self) -> int:
        return self.worker_reward_tokens * self.atomic_units_per_token

    @property
    def full_treasury_atomic(self) -> int:
        return self.full_consensus_treasury_tokens * self.atomic_units_per_token

    @property
    def majority_treasury_atomic(self) -> int:
        return self.majority_consensus_treasury_tokens * self.atomic_units_per_token

    def supports(self, task_type: str) -> bool:
        return task_type in self.task_type_strategies

    def required_fields(self, task_type: str) -> tuple[str, ...]:
        return self.task_required_fields.get(task_type, ())

    def similarity_params(self) -> SimilarityParams:
        """Comparison parameters frozen with the session snapshot."""
        return SimilarityParams(
            jaccard_weight_milli=self.jaccard_weight_milli,
            levenshtein_weight_milli=self.levenshtein_weight_milli,
            threshold_milli=self.similarity_threshold_milli,
            maximum_chars=self.maximum_comparison_chars,
            time_budget_ms=self.comparison_time_budget_ms,
            normalization_version=self.normalization_version,
        )

    def snapshot(self) -> dict[str, Any]:
        document = asdict(self)
        document["algorithmVersion"] = ALGORITHM_VERSION
        document["supported_languages"] = list(self.supported_languages)
        document["task_required_fields"] = {key: list(value) for key, value in self.task_required_fields.items()}
        return document

    def snapshot_sha256(self) -> str:
        return snapshot_sha256(self.snapshot())


def snapshot_sha256(snapshot: dict[str, Any]) -> str:
    canonical = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def config_from_snapshot(snapshot: dict[str, Any]) -> ConsensusConfig:
    """Rebuild the frozen configuration a session started with."""
    values = {key: value for key, value in snapshot.items() if key != "algorithmVersion"}
    try:
        values["supported_languages"] = tuple(values["supported_languages"])
        values["task_type_strategies"] = dict(values["task_type_strategies"])
        values["task_required_fields"] = {
            key: tuple(value) for key, value in dict(values["task_required_fields"]).items()
        }
        config = ConsensusConfig(**values)
    except (KeyError, TypeError) as exc:
        raise ConsensusError("CONSENSUS_SNAPSHOT_INCOMPATIBLE", str(exc)) from exc
    validate_config(config)
    return config


def _policy_path(root: Path | None) -> Path:
    repo_root = root or Path(__file__).resolve().parents[4]
    return repo_root / "dsl" / "policies" / "consensus" / "fibonai-mvp-consensus-v1.yaml"


def load_config(
    root: Path | None = None,
    *,
    overrides: dict[str, Any] | None = None,
    environ: dict[str, str] | None = None,
) -> ConsensusConfig:
    document = yaml.safe_load(_policy_path(root).read_text(encoding="utf-8"))
    if not isinstance(document, dict) or document.get("kind") != "ConsensusPolicy":
        raise ConsensusError("CONSENSUS_POLICY_INVALID")
    spec = dict(document.get("spec") or {})
    if overrides:
        spec.update(overrides)
    env = os.environ if environ is None else environ
    flag = env.get(ENABLED_ENV)
    if flag is not None:
        spec["enabled"] = flag.strip().lower() in {"1", "true", "yes", "on"}
    metadata = document.get("metadata") or {}
    config = config_from_spec(spec, policy_version=str(metadata.get("version", "")))
    return config


def config_from_spec(spec: dict[str, Any], *, policy_version: str) -> ConsensusConfig:
    from edgemint.economy.fibonai_token import cached_economy

    try:
        deadlines = spec["deadlines"]
        retries = spec["retries"]
        eligibility = spec["eligibility"]
        response = spec["response"]
        comparison = spec["comparison"]
        financial = spec["financialPolicies"]
        config = ConsensusConfig(
            policy_version=policy_version,
            enabled=spec["enabled"],
            worker_count=spec["workerCount"],
            maximum_worker_count=spec["maximumWorkerCount"],
            minimum_agreement_count=spec["minimumAgreementCount"],
            maximum_rounds=spec["maximumRounds"],
            enable_worker_expansion=spec["enableWorkerExpansion"],
            enable_worker_replacement=spec["enableWorkerReplacement"],
            similarity_threshold_milli=spec["similarityThresholdMilli"],
            threshold_status=spec["thresholdStatus"],
            comparison_algorithm=comparison["algorithm"],
            normalization_version=comparison["normalizationVersion"],
            jaccard_weight_milli=comparison["jaccardWeightMilli"],
            levenshtein_weight_milli=comparison["levenshteinWeightMilli"],
            maximum_comparison_chars=comparison["maximumComparisonChars"],
            comparison_time_budget_ms=comparison["comparisonTimeBudgetMs"],
            task_cost_tokens=spec["taskCostTokens"],
            worker_reward_tokens=spec["workerRewardTokens"],
            full_consensus_treasury_tokens=spec["fullConsensusTreasuryRewardTokens"],
            majority_consensus_treasury_tokens=spec["majorityConsensusTreasuryRewardTokens"],
            require_independent_owners=spec["requireIndependentOwners"],
            enable_reference_tasks=spec["enableReferenceTasks"],
            enable_reputation_updates=spec["enableReputationUpdates"],
            enable_real_token_settlement=spec["enableRealTokenSettlement"],
            selection_seconds=deadlines["selectionSeconds"],
            response_seconds=deadlines["responseSeconds"],
            session_expiration_seconds=deadlines["sessionExpirationSeconds"],
            evaluation_lease_seconds=deadlines["evaluationLeaseSeconds"],
            maximum_comparison_attempts=retries["maximumComparisonAttempts"],
            maximum_settlement_attempts=retries["maximumSettlementAttempts"],
            minimum_trust_bps=eligibility["minimumTrustBps"],
            heartbeat_max_age_seconds=eligibility["heartbeatMaxAgeSeconds"],
            response_minimum_chars=response["minimumChars"],
            response_maximum_chars=response["maximumChars"],
            task_type_strategies=dict(spec["taskTypeStrategies"]),
            task_required_fields={
                str(key): tuple(value) for key, value in dict(spec.get("taskRequiredFields") or {}).items()
            },
            supported_languages=tuple(spec["supportedLanguages"]),
            majority_tie_break=spec["majorityTieBreak"],
            treasury_account_id=spec["treasuryAccountId"],
            settlement_policy=financial["settlement"],
            no_consensus_policy=financial["noConsensus"],
            execution_failure_policy=financial["executionFailure"],
            cancellation_policy=financial["cancellation"],
            reference_task_funding=financial["referenceTaskFunding"],
            atomic_units_per_token=cached_economy().atomic_units_per_token,
        )
    except (KeyError, TypeError) as exc:
        raise ConsensusError("CONSENSUS_POLICY_INVALID", str(exc)) from exc
    validate_config(config)
    return config


def _is_int(value: object) -> bool:
    return type(value) is int


def validate_config(config: ConsensusConfig) -> None:
    """Reject any configuration that weakens the fixed three-worker MVP rules."""
    if config.worker_count != FIXED_WORKER_COUNT or config.maximum_worker_count != FIXED_WORKER_COUNT:
        raise ConsensusError("CONSENSUS_WORKER_COUNT_FIXED_AT_THREE")
    if config.minimum_agreement_count != MINIMUM_AGREEMENT_COUNT:
        raise ConsensusError("CONSENSUS_MINIMUM_AGREEMENT_FIXED_AT_TWO")
    if config.maximum_rounds != MAXIMUM_ROUNDS:
        raise ConsensusError("CONSENSUS_SINGLE_ROUND_ONLY")
    if config.enable_worker_expansion is not False or config.enable_worker_replacement is not False:
        raise ConsensusError("CONSENSUS_WORKER_EXPANSION_FORBIDDEN")
    if config.enable_real_token_settlement is not False:
        raise ConsensusError("CONSENSUS_REAL_SETTLEMENT_NOT_APPROVED")
    if config.require_independent_owners is not True:
        raise ConsensusError("CONSENSUS_INDEPENDENT_OWNERS_REQUIRED")
    for name in ("enabled", "enable_reference_tasks", "enable_reputation_updates"):
        if type(getattr(config, name)) is not bool:
            raise ConsensusError("CONSENSUS_POLICY_INVALID", name)
    for name in ("similarity_threshold_milli", "jaccard_weight_milli", "levenshtein_weight_milli"):
        value = getattr(config, name)
        if not _is_int(value) or not 0 <= value <= 1000:
            raise ConsensusError("CONSENSUS_THRESHOLD_INVALID", name)
    if config.jaccard_weight_milli + config.levenshtein_weight_milli != 1000:
        raise ConsensusError("CONSENSUS_COMPARISON_WEIGHTS_MUST_SUM_TO_1000")
    if config.comparison_algorithm != COMPARISON_ALGORITHM:
        raise ConsensusError("CONSENSUS_COMPARISON_ALGORITHM_UNSUPPORTED", str(config.comparison_algorithm))
    if config.normalization_version != NORMALIZATION_VERSION:
        raise ConsensusError("CONSENSUS_NORMALIZATION_VERSION_UNSUPPORTED", str(config.normalization_version))
    if not _is_int(config.maximum_comparison_chars) or not 1 <= config.maximum_comparison_chars <= 100_000:
        raise ConsensusError("CONSENSUS_COMPARISON_LIMIT_INVALID", "maximum_comparison_chars")
    if not _is_int(config.comparison_time_budget_ms) or not 1 <= config.comparison_time_budget_ms <= 60_000:
        raise ConsensusError("CONSENSUS_COMPARISON_LIMIT_INVALID", "comparison_time_budget_ms")
    if config.threshold_status not in {"experimental", "calibrated"}:
        raise ConsensusError("CONSENSUS_POLICY_INVALID", "threshold_status")
    money = (
        config.task_cost_tokens,
        config.worker_reward_tokens,
        config.full_consensus_treasury_tokens,
        config.majority_consensus_treasury_tokens,
        config.atomic_units_per_token,
    )
    if any(not _is_int(value) or value <= 0 for value in money):
        raise ConsensusError("CONSENSUS_SETTLEMENT_AMOUNT_INVALID")
    if config.task_cost_tokens != 40:
        raise ConsensusError("CONSENSUS_TASK_COST_FIXED_AT_40")
    cost = config.task_cost_tokens
    if 3 * config.worker_reward_tokens + config.full_consensus_treasury_tokens != cost:
        raise ConsensusError("CONSENSUS_FULL_SPLIT_NOT_CONSERVED")
    if 2 * config.worker_reward_tokens + config.majority_consensus_treasury_tokens != cost:
        raise ConsensusError("CONSENSUS_MAJORITY_SPLIT_NOT_CONSERVED")
    positive = (
        config.selection_seconds,
        config.response_seconds,
        config.session_expiration_seconds,
        config.evaluation_lease_seconds,
        config.maximum_comparison_attempts,
        config.maximum_settlement_attempts,
        config.heartbeat_max_age_seconds,
        config.response_minimum_chars,
        config.response_maximum_chars,
    )
    if any(not _is_int(value) or value <= 0 for value in positive):
        raise ConsensusError("CONSENSUS_POLICY_INVALID", "non-positive limit")
    if config.maximum_comparison_attempts > 5 or config.maximum_settlement_attempts > 10:
        raise ConsensusError("CONSENSUS_RETRY_LIMIT_UNBOUNDED")
    if config.response_minimum_chars > config.response_maximum_chars:
        raise ConsensusError("CONSENSUS_POLICY_INVALID", "response length bounds")
    if not _is_int(config.minimum_trust_bps) or not 0 <= config.minimum_trust_bps <= 10_000:
        raise ConsensusError("CONSENSUS_POLICY_INVALID", "minimum_trust_bps")
    if not config.task_type_strategies or any(
        kind not in STRATEGY_KINDS for kind in config.task_type_strategies.values()
    ):
        raise ConsensusError("CONSENSUS_POLICY_INVALID", "task_type_strategies")
    for task_type, fields in config.task_required_fields.items():
        if config.task_type_strategies.get(task_type) != "structured_json" or not all(
            isinstance(path, str) and path for path in fields
        ):
            raise ConsensusError("CONSENSUS_POLICY_INVALID", f"required fields for {task_type}")
    if config.majority_tie_break not in TIE_BREAKS:
        raise ConsensusError("CONSENSUS_POLICY_INVALID", "majority_tie_break")
    if not config.treasury_account_id.startswith("treasury:"):
        raise ConsensusError("CONSENSUS_POLICY_INVALID", "treasury_account_id")
    if config.settlement_policy != "intent_only":
        raise ConsensusError("CONSENSUS_REAL_SETTLEMENT_NOT_APPROVED")
    for name in ("no_consensus_policy", "execution_failure_policy", "cancellation_policy"):
        if getattr(config, name) not in HOLD_OR_REFUND:
            raise ConsensusError("CONSENSUS_POLICY_INVALID", name)
    if config.reference_task_funding != "unapproved":
        raise ConsensusError("CONSENSUS_POLICY_INVALID", "reference_task_funding")


@lru_cache
def cached_config() -> ConsensusConfig:
    return load_config()


def current_config() -> ConsensusConfig:
    """Configuration for new sessions. Running sessions use their own frozen snapshot."""
    return cached_config()
