"""Admin-editable platform settings: FIBON price, monthly allowance, Stripe, task price and reward.

Every value is an integer (FIBON atomic units or micro-USD) or a boolean. Stripe keys are
Fernet-encrypted with ``EDGEMINT_SETTINGS_ENCRYPTION_KEY`` and are never returned by the API.
Reads go through a short-TTL cache so a change applies to every service without a restart.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from edgemint.building_blocks.settings import get_settings
from edgemint.building_blocks.sync_database import sync_database_configured, sync_transaction
from edgemint.economy.fibonai_token import AcceptedTaskQuote, cached_economy, quote_accepted_task

CACHE_TTL_SECONDS = 5.0
MICRO_USD_PER_USD = 1_000_000
MICRO_USD_PER_CENT = 10_000

INT_SETTINGS = (
    "fibon_price_micro_usd",
    "monthly_free_fibon_atomic",
    "purchase_min_micro_usd",
    "purchase_max_micro_usd",
    "task_price_atomic",
    "task_reward_atomic",
    "max_grant_atomic",
)
BOOL_SETTINGS = ("stripe_enabled",)
SECRET_SETTINGS = ("stripe_secret_key", "stripe_webhook_secret", "stripe_publishable_key")
ALL_SETTINGS = (*INT_SETTINGS, *BOOL_SETTINGS, *SECRET_SETTINGS)

API_NAMES = {
    "fibon_price_micro_usd": "fibonPriceMicroUsd",
    "monthly_free_fibon_atomic": "monthlyFreeFibonAtomic",
    "purchase_min_micro_usd": "purchaseMinMicroUsd",
    "purchase_max_micro_usd": "purchaseMaxMicroUsd",
    "task_price_atomic": "taskPriceAtomic",
    "task_reward_atomic": "taskRewardAtomic",
    "max_grant_atomic": "maxGrantAtomic",
    "stripe_enabled": "stripeEnabled",
    "stripe_secret_key": "stripeSecretKey",
    "stripe_webhook_secret": "stripeWebhookSecret",
    "stripe_publishable_key": "stripePublishableKey",
}


class PlatformSettingsError(ValueError):
    def __init__(self, code: str, *, status: int = 422, detail: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.status = status
        self.detail = detail or code


@dataclass(frozen=True, slots=True)
class StoredSecret:
    ciphertext: str
    last4: str


@dataclass(frozen=True, slots=True)
class PlatformSettings:
    fibon_price_micro_usd: int | None
    monthly_free_fibon_atomic: int
    purchase_min_micro_usd: int
    purchase_max_micro_usd: int
    task_price_atomic: int
    task_reward_atomic: int
    max_grant_atomic: int
    stripe_enabled: bool
    secrets: dict[str, StoredSecret] = field(default_factory=dict)

    def stripe_ready(self) -> bool:
        return (
            self.stripe_enabled
            and self.fibon_price_micro_usd is not None
            and "stripe_secret_key" in self.secrets
            and "stripe_webhook_secret" in self.secrets
        )


def fibon_atomic_per_token() -> int:
    return cached_economy().atomic_units_per_token


def default_settings() -> PlatformSettings:
    policy_quote = quote_accepted_task()
    per_token = fibon_atomic_per_token()
    return PlatformSettings(
        fibon_price_micro_usd=None,
        monthly_free_fibon_atomic=1_500 * per_token,
        purchase_min_micro_usd=5 * MICRO_USD_PER_USD,
        purchase_max_micro_usd=500 * MICRO_USD_PER_USD,
        task_price_atomic=policy_quote.charge_atomic,
        task_reward_atomic=policy_quote.worker_reward_atomic,
        max_grant_atomic=100_000 * per_token,
        stripe_enabled=False,
    )


class SettingsBackend(Protocol):
    def load(self) -> dict[str, Any]: ...

    def save(self, changes: dict[str, Any], history: list[tuple[str, Any, Any]], actor: str) -> None: ...

    def history(self, limit: int) -> list[dict[str, Any]]: ...


class MemorySettingsBackend:
    """Used when no database is configured (unit tests, contract generation)."""

    def __init__(self) -> None:
        self.rows: dict[str, Any] = {}
        self.changes: list[dict[str, Any]] = []

    def load(self) -> dict[str, Any]:
        return dict(self.rows)

    def save(self, changes: dict[str, Any], history: list[tuple[str, Any, Any]], actor: str) -> None:
        for key, value in changes.items():
            if value is None:
                self.rows.pop(key, None)
            else:
                self.rows[key] = value
        for key, old, new in history:
            self.changes.append({"key": key, "oldValue": old, "newValue": new, "changedBy": actor})

    def history(self, limit: int) -> list[dict[str, Any]]:
        return list(reversed(self.changes))[:limit]


class SqlSettingsBackend:
    def load(self) -> dict[str, Any]:
        from sqlalchemy import text

        with sync_transaction() as connection:
            rows = connection.execute(text("SELECT key, value_json FROM public.platform_settings"))
            return {str(row.key): _json_value(row.value_json) for row in rows}

    def save(self, changes: dict[str, Any], history: list[tuple[str, Any, Any]], actor: str) -> None:
        from sqlalchemy import text

        with sync_transaction() as connection:
            for key, value in changes.items():
                if value is None:
                    connection.execute(
                        text("DELETE FROM public.platform_settings WHERE key = :key"), {"key": key}
                    )
                    continue
                connection.execute(
                    text(
                        """
                        INSERT INTO public.platform_settings (key, value_json, updated_by)
                        VALUES (:key, CAST(:value AS jsonb), :actor)
                        ON CONFLICT (key) DO UPDATE
                          SET value_json = EXCLUDED.value_json,
                              updated_by = EXCLUDED.updated_by,
                              updated_at_utc = CURRENT_TIMESTAMP
                        """
                    ),
                    {"key": key, "value": json.dumps(value), "actor": actor},
                )
            for key, old, new in history:
                connection.execute(
                    text(
                        """
                        INSERT INTO public.platform_settings_history (
                          key, old_value_json, new_value_json, changed_by
                        )
                        VALUES (:key, CAST(:old AS jsonb), CAST(:new AS jsonb), :actor)
                        """
                    ),
                    {
                        "key": key,
                        "old": None if old is None else json.dumps(old),
                        "new": None if new is None else json.dumps(new),
                        "actor": actor,
                    },
                )

    def history(self, limit: int) -> list[dict[str, Any]]:
        from sqlalchemy import text

        with sync_transaction() as connection:
            rows = connection.execute(
                text(
                    """
                    SELECT key, old_value_json, new_value_json, changed_by, changed_at_utc
                    FROM public.platform_settings_history
                    ORDER BY changed_at_utc DESC
                    LIMIT :limit
                    """
                ),
                {"limit": limit},
            )
            return [
                {
                    "key": str(row.key),
                    "oldValue": _json_value(row.old_value_json),
                    "newValue": _json_value(row.new_value_json),
                    "changedBy": str(row.changed_by),
                    "changedAt": row.changed_at_utc.isoformat(),
                }
                for row in rows
            ]


def _json_value(value: Any) -> Any:
    if isinstance(value, str):
        return json.loads(value)
    return value


_memory_backend = MemorySettingsBackend()
_sql_backend = SqlSettingsBackend()
_cache_lock = threading.Lock()
_cache: tuple[float, PlatformSettings] | None = None


def settings_backend() -> SettingsBackend:
    return _sql_backend if sync_database_configured() else _memory_backend


def invalidate_settings_cache() -> None:
    global _cache
    with _cache_lock:
        _cache = None


def reset_memory_settings() -> None:
    """Test helper: forget every in-memory override."""
    _memory_backend.rows.clear()
    _memory_backend.changes.clear()
    invalidate_settings_cache()


def _from_rows(rows: dict[str, Any]) -> PlatformSettings:
    current = default_settings()
    values: dict[str, Any] = {}
    for key in INT_SETTINGS:
        raw = rows.get(key)
        if isinstance(raw, dict) and type(raw.get("value")) is int:
            values[key] = raw["value"]
    for key in BOOL_SETTINGS:
        raw = rows.get(key)
        if isinstance(raw, dict) and isinstance(raw.get("value"), bool):
            values[key] = raw["value"]
    secrets: dict[str, StoredSecret] = {}
    for key in SECRET_SETTINGS:
        raw = rows.get(key)
        if isinstance(raw, dict) and isinstance(raw.get("ciphertext"), str):
            secrets[key] = StoredSecret(str(raw["ciphertext"]), str(raw.get("last4") or ""))
    return replace(current, **values, secrets=secrets)


def current_settings(*, now: float | None = None) -> PlatformSettings:
    global _cache
    clock = time.monotonic() if now is None else now
    with _cache_lock:
        if _cache is not None and clock - _cache[0] < CACHE_TTL_SECONDS:
            return _cache[1]
    loaded = _from_rows(settings_backend().load())
    with _cache_lock:
        _cache = (clock, loaded)
    return loaded


def portal_task_quote(settings: PlatformSettings | None = None) -> AcceptedTaskQuote:
    """Price and worker reward for a new portal task, from the admin settings."""
    active = settings or current_settings()
    return quote_accepted_task(
        task_price_atomic=active.task_price_atomic,
        worker_reward_atomic=active.task_reward_atomic,
    )


def fibon_atomic_for_usd(amount_micro_usd: int, price_micro_usd_per_fibon: int) -> int:
    """FIBON atomic units bought for an amount. Integer floor; the remainder stays unbought."""
    if type(amount_micro_usd) is not int or type(price_micro_usd_per_fibon) is not int:
        raise PlatformSettingsError("AMOUNT_MUST_BE_INT")
    if amount_micro_usd <= 0 or price_micro_usd_per_fibon <= 0:
        raise PlatformSettingsError("AMOUNT_INVALID")
    return amount_micro_usd * fibon_atomic_per_token() // price_micro_usd_per_fibon


def _fernet() -> Any:
    key = get_settings().settings_encryption_key
    if not key:
        raise PlatformSettingsError(
            "SETTINGS_ENCRYPTION_UNAVAILABLE",
            status=503,
            detail="EDGEMINT_SETTINGS_ENCRYPTION_KEY is not configured",
        )
    from cryptography.fernet import Fernet

    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, TypeError) as exc:
        raise PlatformSettingsError(
            "SETTINGS_ENCRYPTION_UNAVAILABLE",
            status=503,
            detail="EDGEMINT_SETTINGS_ENCRYPTION_KEY is not a valid Fernet key",
        ) from exc


def decrypt_secret(settings: PlatformSettings, name: str) -> str | None:
    stored = settings.secrets.get(name)
    if stored is None:
        return None
    from cryptography.fernet import InvalidToken

    try:
        return str(_fernet().decrypt(stored.ciphertext.encode("ascii")).decode("utf-8"))
    except InvalidToken as exc:
        raise PlatformSettingsError(
            "SETTINGS_SECRET_UNREADABLE",
            status=503,
            detail=f"{API_NAMES[name]} cannot be decrypted with the configured key; enter it again",
        ) from exc


def public_view(settings: PlatformSettings) -> dict[str, Any]:
    """Settings for the admin panel. Secrets appear only as configured + last 4 characters."""
    body: dict[str, Any] = {API_NAMES[key]: getattr(settings, key) for key in (*INT_SETTINGS, *BOOL_SETTINGS)}
    for key in SECRET_SETTINGS:
        stored = settings.secrets.get(key)
        body[API_NAMES[key]] = {
            "configured": stored is not None,
            "last4": stored.last4 if stored is not None else None,
        }
    body["stripeReady"] = settings.stripe_ready()
    body["encryptionConfigured"] = bool(get_settings().settings_encryption_key)
    body["fibonAtomicPerToken"] = fibon_atomic_per_token()
    return body


def _validate(candidate: PlatformSettings) -> None:
    def positive(name: str, value: int | None) -> None:
        if value is not None and value <= 0:
            raise PlatformSettingsError(
                "SETTING_OUT_OF_RANGE", detail=f"{API_NAMES[name]} must be greater than 0"
            )

    positive("fibon_price_micro_usd", candidate.fibon_price_micro_usd)
    positive("purchase_min_micro_usd", candidate.purchase_min_micro_usd)
    positive("purchase_max_micro_usd", candidate.purchase_max_micro_usd)
    positive("task_price_atomic", candidate.task_price_atomic)
    positive("task_reward_atomic", candidate.task_reward_atomic)
    positive("max_grant_atomic", candidate.max_grant_atomic)
    if candidate.monthly_free_fibon_atomic < 0:
        raise PlatformSettingsError(
            "SETTING_OUT_OF_RANGE", detail="monthlyFreeFibonAtomic must not be negative"
        )
    if candidate.task_reward_atomic > candidate.task_price_atomic:
        raise PlatformSettingsError(
            "TASK_REWARD_ABOVE_PRICE", detail="taskRewardAtomic must not exceed taskPriceAtomic"
        )
    if candidate.purchase_min_micro_usd > candidate.purchase_max_micro_usd:
        raise PlatformSettingsError(
            "PURCHASE_LIMITS_INVALID", detail="purchaseMinMicroUsd must not exceed purchaseMaxMicroUsd"
        )
    for name in ("purchase_min_micro_usd", "purchase_max_micro_usd"):
        if getattr(candidate, name) % MICRO_USD_PER_CENT != 0:
            raise PlatformSettingsError(
                "SETTING_OUT_OF_RANGE", detail=f"{API_NAMES[name]} must be whole cents"
            )
    if candidate.stripe_enabled and not candidate.stripe_ready():
        raise PlatformSettingsError(
            "STRIPE_NOT_CONFIGURED",
            detail="set the FIBON price, Stripe secret key and webhook secret before turning Stripe on",
        )


def apply_update(patch: dict[str, Any], *, actor: str, mfa_verified: bool) -> PlatformSettings:
    """Validate and persist a partial update keyed by internal setting names.

    Integers must be real ints (no floats or strings). A secret is replaced by a non-empty string.
    Price and reward changes only affect tasks and purchases created afterwards: reservations and
    purchases store the values in force when they were created.
    """
    unknown = sorted(set(patch) - set(ALL_SETTINGS))
    if unknown:
        raise PlatformSettingsError("SETTING_UNKNOWN", detail=", ".join(unknown))
    current = _from_rows(settings_backend().load())
    values: dict[str, Any] = {}
    for key in INT_SETTINGS:
        if key not in patch:
            continue
        value = patch[key]
        if key == "fibon_price_micro_usd" and value is None:
            raise PlatformSettingsError("SETTING_OUT_OF_RANGE", detail="fibonPriceMicroUsd cannot be cleared")
        if type(value) is not int:
            raise PlatformSettingsError("SETTING_MUST_BE_INT", detail=f"{API_NAMES[key]} must be an integer")
        values[key] = value
    for key in BOOL_SETTINGS:
        if key in patch:
            if not isinstance(patch[key], bool):
                raise PlatformSettingsError(
                    "SETTING_MUST_BE_BOOL", detail=f"{API_NAMES[key]} must be true or false"
                )
            values[key] = patch[key]
    secret_updates = {key: patch[key] for key in SECRET_SETTINGS if key in patch}
    secrets = dict(current.secrets)
    if secret_updates:
        if not mfa_verified:
            raise PlatformSettingsError(
                "MFA_REQUIRED", status=403, detail="changing Stripe keys requires MFA"
            )
        fernet = _fernet()
        for key, raw in secret_updates.items():
            if not isinstance(raw, str) or not raw.strip() or len(raw) > 512:
                raise PlatformSettingsError(
                    "SETTING_SECRET_INVALID", detail=f"{API_NAMES[key]} must be a non-empty key"
                )
            plain = raw.strip()
            secrets[key] = StoredSecret(fernet.encrypt(plain.encode("utf-8")).decode("ascii"), plain[-4:])
    candidate = replace(current, **values, secrets=secrets)
    _validate(candidate)

    changes: dict[str, Any] = {}
    history: list[tuple[str, Any, Any]] = []
    for key, value in values.items():
        if getattr(current, key) == value:
            continue
        changes[key] = {"value": value}
        history.append((key, {"value": getattr(current, key)}, {"value": value}))
    for key in secret_updates:
        stored = secrets[key]
        changes[key] = {"ciphertext": stored.ciphertext, "last4": stored.last4}
        history.append((key, None, {"changed": True}))
    if changes:
        settings_backend().save(changes, history, actor)
    invalidate_settings_cache()
    return candidate


def settings_history(limit: int = 50) -> list[dict[str, Any]]:
    return settings_backend().history(limit)
