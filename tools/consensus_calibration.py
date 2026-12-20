#!/usr/bin/env python3
"""Measure the model-free consensus comparison on the labeled pair set.

What this measures
    Whether the deterministic comparison (lexical Jaccard + Levenshtein plus the rule
    layer) AGREES with hand-written labels, how fast it is, and how much CPU and memory
    it uses. It is lexical agreement against labels. It is NOT semantic accuracy: the
    algorithm has no notion of meaning, and the dataset is a small synthetic set written
    by hand, not production traffic.

Definitions (positive class = "the system says the pair agrees")
    false agreement      system agrees, label says the pair must not agree
    false disagreement   system disagrees, label says the pair agrees
    precision / recall   of the agree decision against the ``agree`` label

Nothing here changes a threshold or a weight. The sweep is a report so an operator can
see the trade-off; freezing new values is a separate, reviewed policy change.

Output: artifacts/consensus/calibration-deterministic-<date>.json
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import random
import resource
import sys
import time
import tracemalloc
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src" / "backend"))

from edgemint.consensus.agreement import evaluate_pairs  # noqa: E402
from edgemint.consensus.config import load_config  # noqa: E402
from edgemint.consensus.deterministic_checks import ComparisonRules  # noqa: E402
from edgemint.consensus.similarity import (  # noqa: E402
    ComparisonError,
    LexicalComparator,
    SimilarityParams,
)
from edgemint.consensus.validation import ComparableResponse, strategy_for  # noqa: E402

DATASET = ROOT / "src/backend/tests/consensus/fixtures/calibration/pairs.jsonl"
THRESHOLD_SWEEP = list(range(600, 976, 25))
JACCARD_WEIGHT_SWEEP = [0, 200, 400, 500, 600, 800, 1000]
SCALING_SIZES = [200, 1000, 2500, 5000, 8000, 10000]
STRATEGIES = {"free_text": "free_text", "classification": "classification", "structured_json": "structured_json"}
LABEL_NOTE = (
    "Lexical agreement against hand-written labels on a small synthetic set. "
    "Not semantic accuracy, not production traffic, not a quality score."
)


def load_pairs(path: Path = DATASET) -> list[dict[str, Any]]:
    pairs = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    for pair in pairs:
        pair.setdefault("strategy", "structured_json" if pair.get("structured") else "free_text")
    return pairs


def _ratio(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def confusion(predicted: list[bool], actual: list[bool]) -> dict[str, Any]:
    tp = sum(p and a for p, a in zip(predicted, actual, strict=True))
    fp = sum(p and not a for p, a in zip(predicted, actual, strict=True))
    fn = sum(a and not p for p, a in zip(predicted, actual, strict=True))
    tn = sum(not p and not a for p, a in zip(predicted, actual, strict=True))
    return {
        "pairs": len(predicted),
        "agreedCorrectly": tp,
        "falseAgreements": fp,
        "falseDisagreements": fn,
        "disagreedCorrectly": tn,
        "falseAgreementRate": _ratio(fp, fp + tn),
        "falseDisagreementRate": _ratio(fn, fn + tp),
        "precision": _ratio(tp, tp + fp),
        "recall": _ratio(tp, tp + fn),
    }


def detection(flagged: list[bool], actual: list[bool]) -> dict[str, Any]:
    """Rule-layer conflict flags against the ``contradiction`` label."""
    tp = sum(p and a for p, a in zip(flagged, actual, strict=True))
    fp = sum(p and not a for p, a in zip(flagged, actual, strict=True))
    fn = sum(a and not p for p, a in zip(flagged, actual, strict=True))
    tn = sum(not p and not a for p, a in zip(flagged, actual, strict=True))
    return {
        "pairs": len(flagged),
        "contradictionsFlagged": tp,
        "contradictionsMissed": fn,
        "flaggedWithoutContradictionLabel": fp,
        "notFlaggedCorrectly": tn,
        "precision": _ratio(tp, tp + fp),
        "recall": _ratio(tp, tp + fn),
    }


def percentile(sorted_values: list[float], fraction: float) -> float:
    """Nearest-rank percentile of an ascending list."""
    if not sorted_values:
        return 0.0
    rank = max(1, -(-int(fraction * 1000) * len(sorted_values) // 1000))
    return sorted_values[min(rank, len(sorted_values)) - 1]


def latency_summary(samples_ms: list[float]) -> dict[str, float]:
    ordered = sorted(samples_ms)
    return {
        "samples": len(ordered),
        "p50Ms": round(percentile(ordered, 0.50), 4),
        "p95Ms": round(percentile(ordered, 0.95), 4),
        "maxMs": round(ordered[-1], 4) if ordered else 0.0,
        "meanMs": round(sum(ordered) / len(ordered), 4) if ordered else 0.0,
    }


def policy_parameters() -> SimilarityParams:
    config = load_config(environ={})
    return config.similarity_params()


def comparable_pair(pair: dict[str, Any]) -> tuple[Any, dict[str, ComparableResponse] | str]:
    strategy = strategy_for("benchmark.task", {"benchmark.task": pair["strategy"]})
    built: dict[str, ComparableResponse] = {}
    for slot, key in (("A", "left"), ("B", "right")):
        result = strategy.comparable("benchmark.task", pair[key], None)
        if isinstance(result, str):
            return strategy, result
        built[slot] = result
    return strategy, built


def evaluate_one(pair: dict[str, Any], comparator: LexicalComparator) -> dict[str, Any]:
    strategy, built = comparable_pair(pair)
    if isinstance(built, str):
        return {"status": "response_not_comparable", "agree": False, "reasons": [built], "conflicts": []}
    rules = ComparisonRules(required_fields=tuple(pair.get("requiredFields", ())))
    result = evaluate_pairs(built, strategy=strategy, comparator=comparator, rules=rules)
    evaluation = result.pairs["AB"]
    return {
        "status": evaluation.status,
        "agree": evaluation.agree,
        "similarityMilli": evaluation.similarity_milli,
        "lexical": evaluation.lexical,
        "conflicts": list(evaluation.deterministic_conflicts),
        "reasons": list(evaluation.reasons),
    }


def accuracy_report(pairs: list[dict[str, Any]], rows: list[dict[str, Any]]) -> dict[str, Any]:
    actual = [bool(pair["agree"]) for pair in pairs]
    predicted = [bool(row["agree"]) for row in rows]
    contradiction = [bool(pair["contradiction"]) for pair in pairs]
    flagged = [bool(row["conflicts"]) for row in rows]

    def sliced(key: str) -> dict[str, Any]:
        groups: dict[str, list[int]] = defaultdict(list)
        for index, pair in enumerate(pairs):
            groups[str(pair[key])].append(index)
        return {
            name: confusion([predicted[i] for i in indexes], [actual[i] for i in indexes])
            for name, indexes in sorted(groups.items())
        }

    contradiction_agreed = [
        pair["id"] for pair, row in zip(pairs, rows, strict=True) if pair["contradiction"] and row["agree"]
    ]
    return {
        "overall": confusion(predicted, actual),
        "contradictionsAcceptedAsAgreement": {
            "count": len(contradiction_agreed),
            "of": sum(contradiction),
            "ids": contradiction_agreed,
        },
        "ruleLayerContradictionDetection": detection(flagged, contradiction),
        "contradictionsMissedByRuleLayer": [
            pair["id"] for pair, row in zip(pairs, rows, strict=True) if pair["contradiction"] and not row["conflicts"]
        ],
        "falseAgreementIds": [
            pair["id"] for pair, row in zip(pairs, rows, strict=True) if row["agree"] and not pair["agree"]
        ],
        "falseDisagreementIds": [
            pair["id"] for pair, row in zip(pairs, rows, strict=True) if not row["agree"] and pair["agree"]
        ],
        "byStrategy": sliced("strategy"),
        "byLanguage": sliced("lang"),
        "byCategory": sliced("category"),
    }


def sweep(pairs: list[dict[str, Any]], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Threshold and weight sweep over the free-text pairs, from the measured component scores."""
    indexes = [i for i, pair in enumerate(pairs) if pair["strategy"] == "free_text" and rows[i].get("lexical")]
    actual = [bool(pairs[i]["agree"]) for i in indexes]
    results = []
    for jaccard_weight in JACCARD_WEIGHT_SWEEP:
        for threshold in THRESHOLD_SWEEP:
            with_rules = []
            lexical_only = []
            for i in indexes:
                lexical = rows[i]["lexical"]
                final = (jaccard_weight * lexical["jaccardMilli"] + (1000 - jaccard_weight) * lexical["levenshteinMilli"]) // 1000
                passes = bool(lexical["exactMatch"]) or final >= threshold
                lexical_only.append(passes)
                with_rules.append(passes and not rows[i]["conflicts"])
            kept = confusion(with_rules, actual)
            bare = confusion(lexical_only, actual)
            results.append(
                {
                    "jaccardWeightMilli": jaccard_weight,
                    "levenshteinWeightMilli": 1000 - jaccard_weight,
                    "thresholdMilli": threshold,
                    "withRuleLayer": kept,
                    "lexicalOnlyWithoutRuleLayer": {
                        key: bare[key] for key in ("falseAgreementRate", "falseDisagreementRate", "precision", "recall")
                    },
                }
            )
    results.sort(
        key=lambda item: (
            item["withRuleLayer"]["falseAgreementRate"] or 0,
            item["withRuleLayer"]["falseDisagreementRate"] or 0,
        )
    )
    return results


def sweep_summary(grid: list[dict[str, Any]], params: SimilarityParams) -> dict[str, Any]:
    def combined(item: dict[str, Any]) -> float:
        return (item["withRuleLayer"]["falseAgreementRate"] or 0) + (item["withRuleLayer"]["falseDisagreementRate"] or 0)

    policy = next(
        (
            item
            for item in grid
            if item["jaccardWeightMilli"] == params.jaccard_weight_milli and item["thresholdMilli"] == params.threshold_milli
        ),
        None,
    )
    return {
        "note": "Report only. Policy values are unchanged; a new value needs a reviewed policy change.",
        "policyPoint": policy,
        "lowestCombinedErrorTop5": sorted(grid, key=combined)[:5],
    }


def measure_cost(
    pairs: list[dict[str, Any]], comparator: LexicalComparator, repetitions: int
) -> dict[str, Any]:
    # Latency and CPU: wall clock per evaluation, repeated, with tracemalloc OFF (it slows the run).
    samples_ms: list[float] = []
    cpu_start = time.process_time()
    wall_start = time.perf_counter()
    for _ in range(repetitions):
        for pair in pairs:
            started = time.perf_counter_ns()
            evaluate_one(pair, comparator)
            samples_ms.append((time.perf_counter_ns() - started) / 1e6)
    wall_seconds = time.perf_counter() - wall_start
    cpu_seconds = time.process_time() - cpu_start
    evaluations = repetitions * len(pairs)

    # Memory: one pass with tracemalloc; reset the peak per pair to find the worst single pair.
    tracemalloc.start()
    worst = 0
    worst_id = ""
    for pair in pairs:
        tracemalloc.reset_peak()
        baseline = tracemalloc.get_traced_memory()[0]
        evaluate_one(pair, comparator)
        peak = tracemalloc.get_traced_memory()[1] - baseline
        if peak > worst:
            worst, worst_id = peak, pair["id"]
    tracemalloc.stop()
    return {
        "evaluations": evaluations,
        "latency": latency_summary(samples_ms),
        "cpuSecondsTotal": round(cpu_seconds, 4),
        "cpuMsPerEvaluation": round(cpu_seconds * 1000 / evaluations, 4),
        "wallSecondsTotal": round(wall_seconds, 4),
        "tracemallocPeakBytesWorstPair": worst,
        "tracemallocWorstPairId": worst_id,
    }


_WORDS = (
    "invoice order payment customer delivery warehouse account policy review contract report service "
    "update request status system record balance supplier shipment notice meeting schedule project "
    "budget quality support ticket refund return approval document manager team release version"
).split()


def synthetic_text(rng: random.Random, characters: int) -> str:
    parts: list[str] = []
    length = 0
    while length < characters:
        sentence = " ".join(rng.choice(_WORDS) for _ in range(rng.randint(6, 14))).capitalize() + ". "
        parts.append(sentence)
        length += len(sentence)
    return "".join(parts)[:characters].rstrip()


def edited_copy(rng: random.Random, text: str, fraction: float) -> str:
    words = text.split(" ")
    for index in range(len(words)):
        if rng.random() < fraction:
            words[index] = rng.choice(_WORDS)
    return " ".join(words)[: len(text)].rstrip()


def measure_scaling(comparator: LexicalComparator, seed: int, repetitions: int) -> list[dict[str, Any]]:
    """Cost versus response length on synthetic text (unlabeled; no accuracy is claimed)."""
    strategy = strategy_for("benchmark.task", {"benchmark.task": "free_text"})
    rows = []
    limit = comparator.params.maximum_chars
    for size in SCALING_SIZES + [limit + 1]:
        rng = random.Random(seed + size)
        base = synthetic_text(rng, size)
        cases = {
            "near_identical_3pct_edits": edited_copy(rng, base, 0.03),
            "unrelated_text_worst_case": synthetic_text(random.Random(seed * 7 + size), size),
        }
        for name, other in cases.items():
            built = {"A": ComparableResponse(base), "B": ComparableResponse(other)}
            samples: list[float] = []
            outcome = "agree_or_disagree"
            cpu_start = time.process_time()
            for _ in range(repetitions):
                started = time.perf_counter_ns()
                result = evaluate_pairs(built, strategy=strategy, comparator=comparator)
                samples.append((time.perf_counter_ns() - started) / 1e6)
                evaluation = result.pairs["AB"]
                if evaluation.status == "evaluation_failed":
                    outcome = evaluation.reasons[0]
            cpu_ms = (time.process_time() - cpu_start) * 1000 / repetitions
            tracemalloc.start()
            try:
                evaluate_pairs(built, strategy=strategy, comparator=comparator)
            except ComparisonError:
                pass
            peak = tracemalloc.get_traced_memory()[1]
            tracemalloc.stop()
            rows.append(
                {
                    "characters": size,
                    "case": name,
                    "outcome": outcome,
                    "latency": latency_summary(samples),
                    "cpuMsPerEvaluation": round(cpu_ms, 4),
                    "tracemallocPeakBytes": peak,
                }
            )
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--repetitions", type=int, default=20, help="repeats per pair for latency and CPU")
    parser.add_argument("--scaling-repetitions", type=int, default=5)
    parser.add_argument("--seed", type=int, default=20261219, help="seed for the synthetic scaling text")
    parser.add_argument("--skip-scaling", action="store_true")
    args = parser.parse_args()

    pairs = load_pairs()
    params = policy_parameters()
    comparator = LexicalComparator(params)
    rss_before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss

    rows = [evaluate_one(pair, comparator) for pair in pairs]
    for pair, row in zip(pairs, rows, strict=True):
        row["id"] = pair["id"]
        row["category"] = pair["category"]
        row["labelAgree"] = bool(pair["agree"])
        row["labelContradiction"] = bool(pair["contradiction"])

    report: dict[str, Any] = {
        "generatedAt": datetime.now(tz=UTC).isoformat(),
        "kind": "deterministic-lexical-agreement",
        "labelNote": LABEL_NOTE,
        "mlModels": [],
        "network": "none",
        "dataset": {
            "path": str(DATASET.relative_to(ROOT)),
            "pairs": len(pairs),
            "byStrategy": {k: sum(p["strategy"] == k for p in pairs) for k in STRATEGIES},
            "languages": sorted({pair["lang"] for pair in pairs}),
            "provenance": "hand-written synthetic pairs; labels assigned by the author; not production traffic",
        },
        "parameters": params.descriptor(),
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "cpuCount": os.cpu_count(),
        },
        "accuracyAgainstLabels": accuracy_report(pairs, rows),
        "cost": measure_cost(pairs, comparator, args.repetitions),
        "rows": rows,
    }
    grid = sweep(pairs, rows)
    report["sweepSummary"] = sweep_summary(grid, params)
    report["sweepGridOrderedByFalseAgreement"] = grid
    if not args.skip_scaling:
        report["scalingOnSyntheticText"] = measure_scaling(comparator, args.seed, args.scaling_repetitions)
    report["memory"] = {
        "ruMaxrssMiBBefore": round(rss_before / 1024, 1),
        "ruMaxrssMiBAfter": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
        "note": "ru_maxrss is the whole process high-water mark (interpreter and imports included)",
    }

    output = args.output or ROOT / "artifacts" / "consensus" / f"calibration-deterministic-{datetime.now(tz=UTC):%Y-%m-%d}.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    overall = report["accuracyAgainstLabels"]["overall"]
    print(
        json.dumps(
            {
                "status": "WRITTEN",
                "output": str(output.relative_to(ROOT)) if output.is_relative_to(ROOT) else str(output),
                "pairs": len(pairs),
                "overall": overall,
                "contradictionsAcceptedAsAgreement": report["accuracyAgainstLabels"][
                    "contradictionsAcceptedAsAgreement"
                ]["count"],
                "latency": report["cost"]["latency"],
                "note": LABEL_NOTE,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
