"""Admin platform settings: integer validation, encrypted Stripe keys, history and cache."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from edgemint.billing import platform_settings as ps
from edgemint.building_blocks.settings import get_settings


@pytest.fixture
def encryption_key(monkeypatch: pytest.MonkeyPatch) -> str:
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setenv("EDGEMINT_SETTINGS_ENCRYPTION_KEY", key)
    get_settings.cache_clear()
    yield key
    get_settings.cache_clear()


def test_defaults_match_the_plan() -> None:
    current = ps.current_settings()
    assert current.fibon_price_micro_usd is None
    assert current.monthly_free_fibon_atomic == 1_500 * 10_000
    assert current.purchase_min_micro_usd == 5_000_000
    assert current.purchase_max_micro_usd == 500_000_000
    assert current.task_price_atomic == 40 * 10_000
    assert current.task_reward_atomic == 30 * 10_000
    assert current.max_grant_atomic == 100_000 * 10_000
    assert current.stripe_enabled is False
    assert current.stripe_ready() is False


@pytest.mark.parametrize(
    ("patch", "code"),
    [
        ({"task_reward_atomic": 500_000}, "TASK_REWARD_ABOVE_PRICE"),
        ({"task_reward_atomic": 0}, "SETTING_OUT_OF_RANGE"),
        ({"task_price_atomic": 0}, "SETTING_OUT_OF_RANGE"),
        ({"fibon_price_micro_usd": 0}, "SETTING_OUT_OF_RANGE"),
        ({"purchase_min_micro_usd": 600_000_000}, "PURCHASE_LIMITS_INVALID"),
        ({"purchase_min_micro_usd": 5_000_001}, "SETTING_OUT_OF_RANGE"),
        ({"task_price_atomic": 400_000.0}, "SETTING_MUST_BE_INT"),
        ({"task_price_atomic": "400000"}, "SETTING_MUST_BE_INT"),
        ({"task_price_atomic": True}, "SETTING_MUST_BE_INT"),
        ({"stripe_enabled": "yes"}, "SETTING_MUST_BE_BOOL"),
        ({"stripe_enabled": True}, "STRIPE_NOT_CONFIGURED"),
        ({"surprise": 1}, "SETTING_UNKNOWN"),
    ],
)
def test_invalid_updates_are_rejected_and_nothing_is_stored(patch: dict, code: str) -> None:
    with pytest.raises(ps.PlatformSettingsError) as rejected:
        ps.apply_update(patch, actor="ops@example.com", mfa_verified=True)
    assert rejected.value.code == code
    assert ps.settings_history() == []
    assert ps.current_settings() == ps.default_settings()


def test_valid_update_is_recorded_in_history_and_visible_immediately() -> None:
    ps.current_settings()
    ps.apply_update(
        {"task_price_atomic": 500_000, "task_reward_atomic": 350_000},
        actor="ops@example.com",
        mfa_verified=False,
    )
    current = ps.current_settings()
    assert current.task_price_atomic == 500_000
    assert current.task_reward_atomic == 350_000
    quote = ps.portal_task_quote(current)
    assert (quote.charge_atomic, quote.worker_reward_atomic, quote.treasury_atomic) == (
        500_000,
        350_000,
        150_000,
    )
    history = ps.settings_history()
    assert {item["key"] for item in history} == {"task_price_atomic", "task_reward_atomic"}
    assert all(item["changedBy"] == "ops@example.com" for item in history)


def test_cache_expires_after_the_ttl() -> None:
    ps.current_settings(now=100.0)
    ps._memory_backend.rows["task_reward_atomic"] = {"value": 100_000}
    assert ps.current_settings(now=101.0).task_reward_atomic == 300_000
    assert ps.current_settings(now=100.0 + ps.CACHE_TTL_SECONDS + 1).task_reward_atomic == 100_000


def test_stripe_keys_are_encrypted_never_returned_and_history_says_changed(encryption_key: str) -> None:
    secret = "fake-secret-key-value-9876"  # noqa: S105
    ps.apply_update(
        {
            "stripe_secret_key": secret,
            "stripe_webhook_secret": "whsec_exampleWebhook1234",
            "fibon_price_micro_usd": 10_000,
            "stripe_enabled": True,
        },
        actor="ops@example.com",
        mfa_verified=True,
    )
    stored = ps._memory_backend.rows["stripe_secret_key"]
    assert secret not in repr(stored)
    current = ps.current_settings()
    assert current.stripe_ready() is True
    assert ps.decrypt_secret(current, "stripe_secret_key") == secret
    view = ps.public_view(current)
    assert view["stripeSecretKey"] == {"configured": True, "last4": "9876"}
    assert view["stripePublishableKey"] == {"configured": False, "last4": None}
    assert secret not in repr(view)
    secret_history = [item for item in ps.settings_history() if item["key"] == "stripe_secret_key"]
    assert secret_history == [
        {
            "key": "stripe_secret_key",
            "oldValue": None,
            "newValue": {"changed": True},
            "changedBy": "ops@example.com",
        }
    ]
    assert secret not in repr(ps.settings_history())


def test_changing_stripe_keys_requires_mfa(encryption_key: str) -> None:
    with pytest.raises(ps.PlatformSettingsError) as rejected:
        ps.apply_update({"stripe_secret_key": "fake-secret-x1234"}, actor="ops@example.com", mfa_verified=False)
    assert rejected.value.code == "MFA_REQUIRED"
    assert "stripe_secret_key" not in ps._memory_backend.rows


def test_stripe_keys_need_the_encryption_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EDGEMINT_SETTINGS_ENCRYPTION_KEY", raising=False)
    get_settings.cache_clear()
    try:
        with pytest.raises(ps.PlatformSettingsError) as rejected:
            ps.apply_update(
                {"stripe_secret_key": "fake-secret-x1234"}, actor="ops@example.com", mfa_verified=True
            )
        assert rejected.value.code == "SETTINGS_ENCRYPTION_UNAVAILABLE"
    finally:
        get_settings.cache_clear()


def test_fibon_for_usd_is_integer_floor() -> None:
    assert ps.fibon_atomic_for_usd(5_000_000, 10_000) == 500 * 10_000
    assert ps.fibon_atomic_for_usd(10_000_000, 30_000) == 3_333_333
    with pytest.raises(ps.PlatformSettingsError):
        ps.fibon_atomic_for_usd(5.0, 10_000)  # type: ignore[arg-type]
    with pytest.raises(ps.PlatformSettingsError):
        ps.fibon_atomic_for_usd(5_000_000, 0)
