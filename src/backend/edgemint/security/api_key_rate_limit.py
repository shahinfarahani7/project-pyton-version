"""Per-API-key fixed-window request limit.

The counter lives in this process and is lost on restart. Each key has its own
window. A request is counted only after the secret matches an active key.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import Lock

DEFAULT_API_KEY_RATE_LIMIT = 60
DEFAULT_API_KEY_RATE_WINDOW_SECONDS = 60
_PRUNE_THRESHOLD = 4096


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    allowed: bool
    limit: int
    remaining: int
    reset_at: datetime


@dataclass
class _Window:
    count: int
    reset_at: datetime


class ApiKeyRateLimiter:
    def __init__(self) -> None:
        self._windows: dict[str, _Window] = {}
        self._lock = Lock()

    def consume(
        self,
        key_id: str,
        *,
        limit: int,
        window_seconds: int,
        now: datetime | None = None,
    ) -> RateLimitDecision:
        if limit < 1 or window_seconds < 1:
            raise ValueError("API_KEY_RATE_LIMIT_INVALID")
        moment = now or datetime.now(UTC)
        if moment.tzinfo is None or moment.utcoffset() is None:
            raise ValueError("API_KEY_RATE_LIMIT_INVALID")
        with self._lock:
            self._prune(moment)
            window = self._windows.get(key_id)
            if window is None or moment >= window.reset_at:
                window = _Window(0, moment + timedelta(seconds=window_seconds))
                self._windows[key_id] = window
            if window.count >= limit:
                return RateLimitDecision(False, limit, 0, window.reset_at)
            window.count += 1
            return RateLimitDecision(True, limit, limit - window.count, window.reset_at)

    def forget(self, key_id: str) -> None:
        with self._lock:
            self._windows.pop(key_id, None)

    def _prune(self, now: datetime) -> None:
        if len(self._windows) < _PRUNE_THRESHOLD:
            return
        expired = [key_id for key_id, window in self._windows.items() if now >= window.reset_at]
        for key_id in expired:
            del self._windows[key_id]


def rate_limit_headers(decision: RateLimitDecision, *, now: datetime | None = None) -> dict[str, str]:
    moment = now or datetime.now(UTC)
    headers = {
        "X-RateLimit-Limit": str(decision.limit),
        "X-RateLimit-Remaining": str(decision.remaining),
        "X-RateLimit-Reset": str(int(decision.reset_at.timestamp())),
    }
    if not decision.allowed:
        wait = math.ceil((decision.reset_at - moment).total_seconds())
        headers["Retry-After"] = str(max(1, wait))
    return headers


limiter = ApiKeyRateLimiter()
