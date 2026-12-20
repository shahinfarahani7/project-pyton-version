from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from random import Random
from typing import Any

from edgemint.consensus.config import ConsensusConfig, load_config
from edgemint.consensus.engine import ConsensusEngine
from edgemint.consensus.metrics import ConsensusMetrics
from edgemint.consensus.records import AssignmentRecord, SessionRecord
from edgemint.consensus.repository import MemoryConsensusRepository
from edgemint.consensus.selection import WorkerCandidate
from edgemint.consensus.similarity import (
    ComparisonUnavailable,
    LexicalComparator,
    NormalizedText,
    SimilarityScore,
)

NOW = datetime(2026, 12, 19, 8, 0, tzinfo=UTC)
WORKSPACE = "00000000-0000-0000-0000-00000000000c"
OWNERS = [f"00000000-0000-4000-8000-{index:012d}" for index in range(1, 10)]
PAYLOAD = hashlib.sha256(b"What is the capital of France?").hexdigest()

# Three different wordings that agree pairwise under the shipped lexical rules (checked in test_engine).
PARIS = (
    "The capital city of France is Paris, located on the Seine river in the north of the country.",
    "The capital city of France is Paris, located on the river Seine in the north of the country.",
    "The capital city of France is Paris, located along the Seine river in the north of the country.",
)
BERLIN = "Berlin is the capital of Germany and the largest city in the country."
LYON = "Lyon is the capital of France."


def seeded(seed: int) -> Random:
    """Reproducible selection order for tests; production uses ``secrets.SystemRandom``."""
    return Random(seed)  # noqa: S311


def make_config(*, comparison: dict[str, Any] | None = None, **overrides: Any) -> ConsensusConfig:
    """Shipped policy with consensus enabled. ``comparison`` overrides single comparison settings."""
    if comparison is not None:
        base = load_config(environ={})
        merged: dict[str, Any] = {
            "algorithm": base.comparison_algorithm,
            "normalizationVersion": base.normalization_version,
            "jaccardWeightMilli": base.jaccard_weight_milli,
            "levenshteinWeightMilli": base.levenshtein_weight_milli,
            "maximumComparisonChars": base.maximum_comparison_chars,
            "comparisonTimeBudgetMs": base.comparison_time_budget_ms,
        }
        merged.update(comparison)
        overrides["comparison"] = merged
    return load_config(environ={}, overrides={"enabled": True, **overrides})


class FlakyComparator(LexicalComparator):
    """The shipped comparator that fails a set number of times first, like a starved or broken host.

    ``fail_on`` picks the step: ``normalize`` or ``score``. Failures raise
    ``ComparisonUnavailable``; once the budget is spent it behaves exactly like the real one.
    """

    def __init__(self, params: Any, *, fail_times: int, fail_on: str = "score") -> None:
        super().__init__(params)
        self.fail_times = fail_times
        self.fail_on = fail_on
        self.calls = 0

    def _maybe_fail(self, step: str) -> None:
        if step == self.fail_on:
            self.calls += 1
            if self.fail_times > 0:
                self.fail_times -= 1
                raise ComparisonUnavailable("COMPARISON_TEST_OUTAGE")

    def normalize(self, text: str) -> NormalizedText:
        self._maybe_fail("normalize")
        return super().normalize(text)

    def score(self, left: NormalizedText, right: NormalizedText) -> SimilarityScore:
        self._maybe_fail("score")
        return super().score(left, right)


@dataclass
class FakeFunds:
    released: list[tuple[str, str]] = field(default_factory=list)
    fail: bool = False

    def release(self, workspace_id: str, task_id: str) -> bool:
        if self.fail:
            return False
        self.released.append((workspace_id, task_id))
        return True


@dataclass
class Harness:
    engine: ConsensusEngine
    repository: MemoryConsensusRepository
    funds: FakeFunds
    config_box: dict[str, ConsensusConfig]

    def set_config(self, config: ConsensusConfig) -> None:
        self.config_box["config"] = config


def make_harness(
    *,
    config: ConsensusConfig | None = None,
    repository: MemoryConsensusRepository | None = None,
    comparator_provider: Callable[[ConsensusConfig], LexicalComparator] | None = None,
) -> Harness:
    repository = repository or MemoryConsensusRepository()
    funds = FakeFunds()
    box = {"config": config or make_config()}
    extra: dict[str, Any] = {}
    if comparator_provider is not None:
        extra["comparator_provider"] = comparator_provider
    engine = ConsensusEngine(
        repository,
        config_provider=lambda: box["config"],
        funds=funds,
        metrics=ConsensusMetrics(),
        **extra,
    )
    return Harness(engine, repository, funds, box)


def candidates(count: int = 3, *, owners: list[str] | None = None, **overrides: Any) -> list[WorkerCandidate]:
    chosen_owners = owners or OWNERS[:count]
    values = {
        "worker_status": "active",
        "trust_bps": 6500,
        "last_seen_at": NOW,
        "available": True,
        "model_ready": True,
    }
    values.update(overrides)
    return [
        WorkerCandidate(device_public_id=f"dev_{index}", owner_principal_id=chosen_owners[index], **values)
        for index in range(count)
    ]


def open_funded(harness: Harness, *, task_id: str = "tsk_cns_1", task_type: str = "text.direct", **kw: Any) -> SessionRecord:
    session = harness.engine.open_session(
        task_id=task_id, workspace_id=WORKSPACE, task_type=task_type, payload_sha256=PAYLOAD, now=NOW, **kw
    )
    return harness.engine.mark_funds_reserved(session.session_id, NOW)


def dispatched(
    harness: Harness, *, task_id: str = "tsk_cns_1", task_type: str = "text.direct", **kw: Any
) -> tuple[SessionRecord, dict[str, AssignmentRecord]]:
    session = open_funded(harness, task_id=task_id, task_type=task_type, **kw)
    assignments = harness.engine.try_dispatch(session.session_id, candidates(), NOW, rng=seeded(7))
    assert assignments is not None and len(assignments) == 3
    return harness.repository.session(session.session_id), {item.slot: item for item in assignments}


def respond(
    harness: Harness,
    assignments: dict[str, AssignmentRecord],
    texts: dict[str, str | None],
    *,
    at: datetime | None = None,
    errors: dict[str, str] | None = None,
) -> dict[str, str]:
    results = {}
    for slot, text in texts.items():
        item = assignments[slot]
        results[slot] = harness.engine.record_response(
            assignment_id=item.assignment_id,
            device_public_id=item.device_public_id,
            now=at or NOW + timedelta(seconds=10),
            result_text=text,
            error_code=(errors or {}).get(slot),
            current_payload_sha256=PAYLOAD,
        ).status
    return results
