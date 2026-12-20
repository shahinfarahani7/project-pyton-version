"""Pairwise agreement for the three fixed pairs AB, AC and BC.

Two responses agree only when both are valid, the task-specific deterministic
checks find no conflicting critical value, and the comparison completed. For free
text the lexical ``FinalSimilarity`` must also reach the frozen threshold.
Classification compares the exact normalized label; structured JSON compares
required fields and every scalar field both responses contain.

A material conflict overrides high similarity. A comparison that cannot finish
(too long, empty after normalization, out of time, internal error) is never
agreement: the pair is ``evaluation_failed`` and counts as no agreement, and a
transient failure raises ``ComparisonUnavailable`` so the engine retries within
its bound. Similarity is lexical; it is not evidence of meaning or correctness.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from edgemint.consensus.config import PAIRS
from edgemint.consensus.deterministic_checks import ComparisonRules
from edgemint.consensus.event_log import log_event
from edgemint.consensus.similarity import (
    ComparisonError,
    ComparisonUnavailable,
    LexicalComparator,
    NormalizedText,
    SimilarityScore,
)
from edgemint.consensus.validation import ComparableResponse, ValidationStrategy


@dataclass(slots=True)
class PairEvaluation:
    pair: str
    left: str
    right: str
    status: str = "not_evaluated"
    agree: bool = False
    similarity_milli: int | None = None
    deterministic_conflicts: tuple[str, ...] = ()
    lexical: dict[str, Any] | None = None
    reasons: list[str] = field(default_factory=list)

    def record(self) -> dict[str, Any]:
        return {
            "pair": self.pair,
            "left": self.left,
            "right": self.right,
            "status": self.status,
            "agree": self.agree,
            "similarityMilli": self.similarity_milli,
            "deterministicConflicts": list(self.deterministic_conflicts),
            "lexical": self.lexical,
            "reasons": list(self.reasons),
        }


@dataclass(slots=True)
class ComparisonTimings:
    comparison_ms: int = 0
    pairs_compared: int = 0


@dataclass(frozen=True, slots=True)
class PairwiseResult:
    pairs: dict[str, PairEvaluation]
    timings: ComparisonTimings
    comparison: dict[str, Any]

    def agreement(self, pair: str) -> bool:
        return self.pairs[pair].agree

    def similarity(self) -> dict[str, int | None]:
        return {key: value.similarity_milli for key, value in self.pairs.items()}


def evaluate_pairs(
    valid: dict[str, ComparableResponse],
    *,
    strategy: ValidationStrategy,
    comparator: LexicalComparator,
    rules: ComparisonRules | None = None,
    context: dict[str, str] | None = None,
) -> PairwiseResult:
    """Evaluate every pair of valid responses. Raises ``ComparisonUnavailable`` for a retryable failure.

    ``context`` (session_id, task_id) only labels the log events written when a comparison fails.
    """
    ids: dict[str, Any] = {k: v for k, v in (context or {}).items() if k in {"session_id", "task_id"}}
    started = time.perf_counter()
    timings = ComparisonTimings()
    rules = rules or ComparisonRules()
    pairs = {f"{a}{b}": PairEvaluation(f"{a}{b}", a, b) for a, b in PAIRS}
    normalized: dict[str, NormalizedText | ComparisonError] = {}
    if strategy.requires_lexical_threshold:
        for slot, response in valid.items():
            try:
                normalized[slot] = comparator.normalize(response.comparison_text)
            except ComparisonUnavailable as error:
                _log_failure("similarity.unavailable", error.code, slot=slot, **ids)
                raise
            except ComparisonError as error:
                normalized[slot] = error
                _log_failure(
                    "similarity.normalize_failed",
                    error.code,
                    slot=slot,
                    chars=len(response.comparison_text),
                    **ids,
                )

    for evaluation in pairs.values():
        if evaluation.left not in valid or evaluation.right not in valid:
            evaluation.reasons.append("RESPONSE_NOT_VALID")
            continue
        try:
            _evaluate_pair(evaluation, valid, normalized, strategy, comparator, rules)
        except ComparisonUnavailable as error:
            _log_failure("similarity.unavailable", error.code, pair=evaluation.pair, **ids)
            raise
        except ComparisonError as error:
            _fail(evaluation, error.code)
            _log_failure("similarity.pair_failed", error.code, pair=evaluation.pair, **ids)
        except Exception as exc:
            _log_failure(
                "rules.unexpected_error",
                f"COMPARISON_FAILED:{type(exc).__name__}",
                pair=evaluation.pair,
                exc=exc,
                **ids,
            )
            raise ComparisonUnavailable(f"COMPARISON_FAILED:{type(exc).__name__}") from exc
        timings.pairs_compared += 1
    timings.comparison_ms = int((time.perf_counter() - started) * 1000)
    return PairwiseResult(pairs, timings, comparator.params.descriptor())


def _log_failure(
    event_code: str,
    code: str,
    *,
    session_id: str | None = None,
    task_id: str | None = None,
    slot: str | None = None,
    exc: BaseException | None = None,
    **attributes: Any,
) -> None:
    """A comparison that could not finish. The pair stays not-agreed; the engine decides about retries."""
    log_event(
        "error" if exc is not None else "warn",
        "rules" if event_code.startswith("rules.") else "similarity",
        event_code,
        f"comparison failed: {code}",
        outcome="failure",
        session_id=session_id,
        task_id=task_id,
        slot=slot,
        error_code=code,
        exc=exc,
        **attributes,
    )


def _fail(evaluation: PairEvaluation, code: str) -> None:
    evaluation.status = "evaluation_failed"
    evaluation.agree = False
    evaluation.reasons.append(code)


def _evaluate_pair(
    evaluation: PairEvaluation,
    valid: dict[str, ComparableResponse],
    normalized: dict[str, NormalizedText | ComparisonError],
    strategy: ValidationStrategy,
    comparator: LexicalComparator,
    rules: ComparisonRules,
) -> None:
    left, right = valid[evaluation.left], valid[evaluation.right]
    score: SimilarityScore | None = None
    if strategy.requires_lexical_threshold:
        a, b = normalized[evaluation.left], normalized[evaluation.right]
        for item in (a, b):
            if isinstance(item, ComparisonError):
                raise item
        assert isinstance(a, NormalizedText) and isinstance(b, NormalizedText)
        score = comparator.score(a, b)
        evaluation.similarity_milli = score.final_milli
        evaluation.lexical = score.record()
    else:
        evaluation.similarity_milli = strategy.informational_similarity_milli(left, right)
    check = strategy.deterministic(left, right, rules)
    evaluation.deterministic_conflicts = check.conflicts
    if check.conflicts:
        evaluation.reasons.append("DETERMINISTIC_CONFLICT")
    if score is not None and not comparator.agrees(score):
        evaluation.reasons.append("SIMILARITY_BELOW_THRESHOLD")
    evaluation.agree = not evaluation.reasons
    evaluation.status = "agree" if evaluation.agree else "disagree"
