from datetime import UTC, datetime, timedelta

from edgemint.security.api_key_rate_limit import ApiKeyRateLimiter, RateLimitDecision, rate_limit_headers


def test_each_key_has_its_own_window_and_resets() -> None:
    limiter = ApiKeyRateLimiter()
    start = datetime(2026, 12, 7, tzinfo=UTC)

    first = limiter.consume("key", limit=2, window_seconds=60, now=start)
    second = limiter.consume("key", limit=2, window_seconds=60, now=start + timedelta(seconds=1))
    assert first.allowed is True
    assert first.remaining == 1
    assert second.allowed is True
    assert second.remaining == 0

    blocked = limiter.consume("key", limit=2, window_seconds=60, now=start + timedelta(seconds=2))
    assert blocked.allowed is False
    assert blocked.remaining == 0
    assert blocked.reset_at == start + timedelta(seconds=60)

    other = limiter.consume("other", limit=2, window_seconds=60, now=start + timedelta(seconds=2))
    assert other.allowed is True
    assert other.remaining == 1

    reopened = limiter.consume("key", limit=2, window_seconds=60, now=start + timedelta(seconds=60))
    assert reopened.allowed is True
    assert reopened.remaining == 1


def test_retry_after_waits_until_the_window_ends() -> None:
    now = datetime(2026, 12, 7, tzinfo=UTC)
    decision = RateLimitDecision(False, 2, 0, now + timedelta(seconds=1.2))
    headers = rate_limit_headers(decision, now=now)
    assert headers["Retry-After"] == "2"
    assert headers["X-RateLimit-Remaining"] == "0"
    assert "Retry-After" not in rate_limit_headers(
        RateLimitDecision(True, 2, 1, now + timedelta(seconds=60)),
        now=now,
    )
