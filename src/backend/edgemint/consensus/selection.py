"""Secure server-side selection of exactly three independent workers.

A device without a known owner is not eligible: different wallets, devices or
IP addresses do not prove independent ownership. Fewer than three eligible
independent workers means no selection; the required count is never reduced.
"""

from __future__ import annotations

import secrets
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from random import Random

from edgemint.consensus.config import FIXED_WORKER_COUNT, ConsensusConfig

SUSPENDED_STATUSES = frozenset({"banned", "quarantined", "suspended", "revoked"})


@dataclass(frozen=True, slots=True)
class WorkerCandidate:
    device_public_id: str
    owner_principal_id: str | None
    worker_status: str
    trust_bps: int
    last_seen_at: datetime | None
    available: bool
    model_ready: bool
    supported_task_types: frozenset[str] | None = None


@dataclass(frozen=True, slots=True)
class EligibilityReport:
    eligible: tuple[WorkerCandidate, ...]
    rejected: dict[str, str] = field(default_factory=dict)


def eligibility(
    candidates: list[WorkerCandidate],
    *,
    task_type: str,
    config: ConsensusConfig,
    now: datetime,
) -> EligibilityReport:
    eligible: list[WorkerCandidate] = []
    rejected: dict[str, str] = {}
    max_age = timedelta(seconds=config.heartbeat_max_age_seconds)
    for candidate in candidates:
        reason: str | None = None
        if candidate.worker_status.lower() in SUSPENDED_STATUSES:
            reason = "WORKER_SUSPENDED"
        elif candidate.worker_status.lower() not in {"active", "ready"}:
            reason = "WORKER_NOT_ACTIVE"
        elif not candidate.owner_principal_id:
            reason = "OWNER_UNKNOWN"
        elif candidate.last_seen_at is None or now - candidate.last_seen_at > max_age:
            reason = "HEARTBEAT_STALE"
        elif not candidate.available:
            reason = "UNAVAILABLE"
        elif not candidate.model_ready:
            reason = "MODEL_NOT_READY"
        elif candidate.trust_bps < config.minimum_trust_bps:
            reason = "REPUTATION_BELOW_MINIMUM"
        elif candidate.supported_task_types is not None and task_type not in candidate.supported_task_types:
            reason = "TASK_TYPE_UNSUPPORTED"
        if reason is None:
            eligible.append(candidate)
        else:
            rejected[candidate.device_public_id] = reason
    return EligibilityReport(tuple(eligible), rejected)


def select_independent_workers(
    eligible: tuple[WorkerCandidate, ...],
    *,
    rng: Random | None = None,
) -> tuple[WorkerCandidate, WorkerCandidate, WorkerCandidate] | None:
    """Shuffle with a CSPRNG and keep the first worker of each distinct owner."""
    pool = list({candidate.device_public_id: candidate for candidate in eligible}.values())
    (rng or secrets.SystemRandom()).shuffle(pool)
    chosen: list[WorkerCandidate] = []
    owners: set[str] = set()
    for candidate in pool:
        owner = candidate.owner_principal_id
        if not owner or owner in owners:
            continue
        chosen.append(candidate)
        owners.add(owner)
        if len(chosen) == FIXED_WORKER_COUNT:
            return chosen[0], chosen[1], chosen[2]
    return None


def repeated_participation(
    history: list[tuple[str, ...]], *, minimum_repeats: int = 3
) -> dict[tuple[str, str], int]:
    """Owner pairs that keep landing on the same tasks. A signal for review, not proof of fraud."""
    counts: Counter[tuple[str, str]] = Counter()
    for owners in history:
        unique = sorted(set(owners))
        for index, left in enumerate(unique):
            for right in unique[index + 1 :]:
                counts[(left, right)] += 1
    return {pair: count for pair, count in counts.items() if count >= minimum_repeats}
