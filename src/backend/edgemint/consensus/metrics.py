"""In-process consensus counters and latency sums with structured log events.

Logs carry identifiers and outcomes only. Prompts, responses, credentials and
wallet keys are never logged.
"""

from __future__ import annotations

import logging
import threading
from collections import defaultdict
from typing import Any

_log = logging.getLogger("edgemint.consensus")

COUNTERS = (
    "sessions_opened",
    "outcome_full_consensus",
    "outcome_majority_consensus",
    "outcome_no_consensus",
    "outcome_ambiguous",
    "execution_failed",
    "evaluation_failed",
    "comparison_pair_failures",
    "responses_received",
    "responses_invalid",
    "responses_timeout",
    "responses_duplicate",
    "responses_late",
    "reference_matches",
    "reference_mismatches",
    "settlement_intents",
    "settlement_success",
    "settlement_failures",
    "settlement_retries",
    "worker_rewards_atomic",
    "treasury_rewards_atomic",
    "customer_refunds_atomic",
    "customer_funds_held_atomic",
    "capacity_failures",
    "log_events_dropped",
    "log_events_failed_writes",
)
LATENCIES = ("consensus_latency_ms", "comparison_latency_ms")


class ConsensusMetrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, int] = defaultdict(int)
        self._latency_sum: dict[str, int] = defaultdict(int)
        self._latency_count: dict[str, int] = defaultdict(int)

    def increment(self, name: str, amount: int = 1) -> None:
        if name not in COUNTERS:
            raise KeyError(name)
        with self._lock:
            self._counters[name] += amount

    def observe(self, name: str, value_ms: int) -> None:
        if name not in LATENCIES:
            raise KeyError(name)
        with self._lock:
            self._latency_sum[name] += value_ms
            self._latency_count[name] += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            counters = {name: self._counters.get(name, 0) for name in COUNTERS}
            latencies = {
                name: {
                    "count": self._latency_count.get(name, 0),
                    "sumMs": self._latency_sum.get(name, 0),
                }
                for name in LATENCIES
            }
        decided = sum(
            counters[name]
            for name in ("outcome_full_consensus", "outcome_majority_consensus", "outcome_no_consensus")
        )
        rates = {}
        if decided:
            rates = {
                "fullConsensusRateBps": counters["outcome_full_consensus"] * 10_000 // decided,
                "majorityConsensusRateBps": counters["outcome_majority_consensus"] * 10_000 // decided,
                "noConsensusRateBps": counters["outcome_no_consensus"] * 10_000 // decided,
                "ambiguousRateBps": counters["outcome_ambiguous"] * 10_000 // decided,
            }
        return {"counters": counters, "latencies": latencies, "rates": rates}

    def reset(self) -> None:
        with self._lock:
            self._counters.clear()
            self._latency_sum.clear()
            self._latency_count.clear()


metrics = ConsensusMetrics()


def log_event(event: str, *, session_id: str, task_id: str, correlation_id: str, **fields: Any) -> None:
    _log.info(
        "consensus %s",
        event,
        extra={
            "consensusEvent": event,
            "sessionId": session_id,
            "taskId": task_id,
            "correlationId": correlation_id,
            **{key: value for key, value in fields.items() if key not in {"text", "prompt", "response"}},
        },
    )
