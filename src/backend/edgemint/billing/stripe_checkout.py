"""Stripe Checkout for FIBON top-ups (USD) and the webhook that credits the paid wallet.

Amounts are micro-USD internally; Stripe receives whole cents. The FIBON price is snapshotted on
the purchase row and in the Checkout Session metadata, so a later price change does not alter a
purchase that is already open.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx

from edgemint.billing.customer_fibon_store import Purchase, fibon_store
from edgemint.billing.platform_settings import (
    MICRO_USD_PER_CENT,
    PlatformSettings,
    PlatformSettingsError,
    current_settings,
    decrypt_secret,
    fibon_atomic_for_usd,
)
from edgemint.building_blocks.settings import get_settings
from edgemint.payments.webhook import verify_stripe_webhook

STRIPE_API = "https://api.stripe.com/v1"
STRIPE_TIMEOUT_SECONDS = 15.0
PAID_EVENTS = frozenset({"checkout.session.completed", "checkout.session.async_payment_succeeded"})
FAILED_EVENTS = frozenset({"checkout.session.async_payment_failed", "checkout.session.expired"})


class PaymentError(Exception):
    def __init__(self, code: str, *, status: int, detail: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.status = status
        self.detail = detail or code


@dataclass(frozen=True, slots=True)
class WebhookOutcome:
    handled: bool
    credited: bool
    purchase_id: str | None = None


def payments_config(settings: PlatformSettings | None = None) -> dict[str, Any]:
    """What the Buy form needs. Keys other than the publishable key are never exposed."""
    active = settings or current_settings()
    enabled = active.stripe_ready()
    return {
        "enabled": enabled,
        "priceMicroUsdPerFibon": active.fibon_price_micro_usd if enabled else None,
        "minMicroUsd": active.purchase_min_micro_usd,
        "maxMicroUsd": active.purchase_max_micro_usd,
        "currency": "usd",
    }


def _require_enabled(settings: PlatformSettings) -> tuple[str, int]:
    if not settings.stripe_ready() or settings.fibon_price_micro_usd is None:
        raise PaymentError("PAYMENTS_DISABLED", status=503, detail="FIBON purchases are not available")
    try:
        secret = decrypt_secret(settings, "stripe_secret_key")
    except PlatformSettingsError as exc:
        raise PaymentError("PAYMENTS_DISABLED", status=503, detail=exc.detail) from exc
    if not secret:
        raise PaymentError("PAYMENTS_DISABLED", status=503, detail="FIBON purchases are not available")
    return secret, settings.fibon_price_micro_usd


def _portal_url() -> str:
    url = (get_settings().customer_portal_public_url or "").rstrip("/")
    if not url.startswith("https://") and not url.startswith("http://"):
        raise PaymentError(
            "PAYMENTS_DISABLED", status=503, detail="EDGEMINT_CUSTOMER_PORTAL_PUBLIC_URL is not configured"
        )
    return url


def create_purchase(
    *,
    workspace_id: UUID,
    principal_id: UUID,
    amount_micro_usd: int,
    idempotency_key: str,
    client: httpx.Client | None = None,
) -> Purchase:
    settings = current_settings()
    secret, price = _require_enabled(settings)
    if type(amount_micro_usd) is not int:
        raise PaymentError("PURCHASE_AMOUNT_INVALID", status=422, detail="amountMicroUsd must be an integer")
    if amount_micro_usd % MICRO_USD_PER_CENT != 0:
        raise PaymentError("PURCHASE_AMOUNT_INVALID", status=422, detail="amount must be whole cents")
    if not settings.purchase_min_micro_usd <= amount_micro_usd <= settings.purchase_max_micro_usd:
        raise PaymentError(
            "PURCHASE_AMOUNT_OUT_OF_RANGE", status=422, detail="amount is outside the purchase limits"
        )
    fibon_atomic = fibon_atomic_for_usd(amount_micro_usd, price)
    if fibon_atomic <= 0:
        raise PaymentError("PURCHASE_AMOUNT_INVALID", status=422, detail="amount buys no FIBON")
    portal = _portal_url()
    store = fibon_store()
    try:
        purchase = store.create_purchase(
            workspace_id,
            principal_id=principal_id,
            amount_micro_usd=amount_micro_usd,
            price_micro_usd_per_fibon=price,
            fibon_atomic=fibon_atomic,
            idempotency_key=idempotency_key,
        )
    except ValueError as exc:
        raise PaymentError(str(exc), status=409) from exc
    if purchase.checkout_url is not None or purchase.status != "pending":
        return purchase
    form = {
        "mode": "payment",
        "success_url": f"{portal}/billing?purchase={purchase.id}&status=success",
        "cancel_url": f"{portal}/billing?purchase={purchase.id}&status=cancelled",
        "client_reference_id": purchase.id,
        "line_items[0][quantity]": "1",
        "line_items[0][price_data][currency]": "usd",
        "line_items[0][price_data][unit_amount]": str(amount_micro_usd // MICRO_USD_PER_CENT),
        "line_items[0][price_data][product_data][name]": "FIBON credit",
        "metadata[purchase_id]": purchase.id,
        "metadata[workspace_id]": str(workspace_id),
        "metadata[fibon_atomic]": str(purchase.fibon_atomic),
        "metadata[price_micro_usd_per_fibon]": str(purchase.price_micro_usd_per_fibon),
    }
    owned = client is None
    http = client or httpx.Client(timeout=STRIPE_TIMEOUT_SECONDS)
    try:
        response = http.post(
            f"{STRIPE_API}/checkout/sessions",
            data=form,
            auth=(secret, ""),
            headers={"Idempotency-Key": f"fibon-purchase-{purchase.id}"},
        )
    except httpx.HTTPError as exc:
        raise PaymentError(
            "PAYMENT_PROVIDER_UNAVAILABLE", status=502, detail="Stripe is not reachable"
        ) from exc
    finally:
        if owned:
            http.close()
    if response.status_code >= 400:
        raise PaymentError(
            "PAYMENT_PROVIDER_REJECTED", status=502, detail=f"Stripe returned HTTP {response.status_code}"
        )
    body = response.json()
    session_id = body.get("id")
    url = body.get("url")
    if not isinstance(session_id, str) or not isinstance(url, str):
        raise PaymentError("PAYMENT_PROVIDER_REJECTED", status=502, detail="Stripe returned no checkout URL")
    return store.attach_checkout(purchase.id, stripe_session_id=session_id, checkout_url=url)


def handle_webhook(
    payload: bytes, signature_header: str | None, *, now: datetime | None = None
) -> WebhookOutcome:
    settings = current_settings()
    try:
        secret = decrypt_secret(settings, "stripe_webhook_secret")
    except PlatformSettingsError as exc:
        raise PaymentError("PAYMENTS_DISABLED", status=503, detail=exc.detail) from exc
    if not secret:
        raise PaymentError("PAYMENTS_DISABLED", status=503, detail="Stripe webhook secret is not configured")
    try:
        valid = bool(signature_header) and verify_stripe_webhook(
            payload=payload, signature_header=signature_header or "", secret=secret
        )
    except ValueError:
        valid = False
    if not valid:
        raise PaymentError("WEBHOOK_SIGNATURE_INVALID", status=400, detail="Stripe signature is invalid")
    try:
        event = json.loads(payload)
    except ValueError as exc:
        raise PaymentError("WEBHOOK_PAYLOAD_INVALID", status=400) from exc
    kind = event.get("type") if isinstance(event, dict) else None
    session = (event.get("data") or {}).get("object") if isinstance(event, dict) else None
    if not isinstance(session, dict) or kind not in PAID_EVENTS | FAILED_EVENTS:
        return WebhookOutcome(handled=False, credited=False)
    purchase_id = (session.get("metadata") or {}).get("purchase_id") or session.get("client_reference_id")
    session_id = session.get("id")
    if not isinstance(purchase_id, str) or not isinstance(session_id, str):
        return WebhookOutcome(handled=False, credited=False)
    store = fibon_store()
    if kind in FAILED_EVENTS:
        store.fail_purchase(purchase_id)
        return WebhookOutcome(handled=True, credited=False, purchase_id=purchase_id)
    if session.get("payment_status") != "paid":
        return WebhookOutcome(handled=False, credited=False, purchase_id=purchase_id)
    amount_cents = session.get("amount_total")
    if type(amount_cents) is not int or (session.get("currency") or "usd") != "usd":
        raise PaymentError("WEBHOOK_PAYLOAD_INVALID", status=400, detail="amount_total is missing")
    purchase = store.purchase(purchase_id)
    if purchase is None:
        raise PaymentError("PURCHASE_NOT_FOUND", status=404)
    from edgemint.dev.fixtures import monthly_allowance_for

    try:
        _, credited = store.complete_purchase(
            purchase_id,
            stripe_session_id=session_id,
            amount_micro_usd=amount_cents * MICRO_USD_PER_CENT,
            monthly_allowance=monthly_allowance_for(purchase.workspace_id),
            now=now or datetime.now(tz=UTC),
        )
    except ValueError as exc:
        raise PaymentError(str(exc), status=409) from exc
    return WebhookOutcome(handled=True, credited=credited, purchase_id=purchase_id)
