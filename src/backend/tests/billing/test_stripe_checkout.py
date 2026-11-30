"""Stripe top-up: checkout creation, signed webhook, one credit per session, integer rounding."""

from __future__ import annotations

import json
import time
from uuid import UUID

import httpx
import pytest
from cryptography.fernet import Fernet
from edgemint.billing import platform_settings as ps
from edgemint.billing import stripe_checkout
from edgemint.billing.customer_fibon_store import memory_store
from edgemint.building_blocks.settings import get_settings
from edgemint.payments.webhook import compute_stripe_signature

WORKSPACE = UUID(int=71)
PRINCIPAL = UUID(int=72)
WEBHOOK_SECRET = "whsec_test_secret_value"  # noqa: S105


@pytest.fixture
def stripe_on(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    monkeypatch.setenv("EDGEMINT_SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("EDGEMINT_CUSTOMER_PORTAL_PUBLIC_URL", "https://app.example.test")
    get_settings.cache_clear()
    ps.apply_update(
        {
            "stripe_secret_key": "fake-secret-checkout-1234",
            "stripe_webhook_secret": WEBHOOK_SECRET,
            "fibon_price_micro_usd": 30_000,
            "stripe_enabled": True,
        },
        actor="ops@example.com",
        mfa_verified=True,
    )
    yield []
    get_settings.cache_clear()


def _client(sent: list[httpx.Request], *, status: int = 200) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(
            status, json={"id": "cs_test_1", "url": "https://checkout.stripe.test/cs_test_1"}
        )

    return httpx.Client(transport=httpx.MockTransport(handler))


def _buy(
    sent: list[httpx.Request], amount: int = 10_000_000, key: str = "purchase-key-000001"
) -> stripe_checkout.Purchase:
    return stripe_checkout.create_purchase(
        workspace_id=WORKSPACE,
        principal_id=PRINCIPAL,
        amount_micro_usd=amount,
        idempotency_key=key,
        client=_client(sent),
    )


def _event(purchase_id: str, *, amount_cents: int = 1_000, kind: str = "checkout.session.completed") -> bytes:
    return json.dumps(
        {
            "type": kind,
            "data": {
                "object": {
                    "id": "cs_test_1",
                    "payment_status": "paid",
                    "amount_total": amount_cents,
                    "currency": "usd",
                    "client_reference_id": purchase_id,
                    "metadata": {"purchase_id": purchase_id},
                }
            },
        }
    ).encode("utf-8")


def _signed(payload: bytes, secret: str = WEBHOOK_SECRET) -> str:
    return compute_stripe_signature(secret=secret, payload=payload, timestamp=int(time.time()))


def _paid_balance() -> int:
    return memory_store.balance(WORKSPACE, monthly_allowance=None, now=_now()).paid_available


def _now():
    from datetime import UTC, datetime

    return datetime.now(tz=UTC)


def test_purchases_are_disabled_until_stripe_is_configured() -> None:
    assert stripe_checkout.payments_config()["enabled"] is False
    with pytest.raises(stripe_checkout.PaymentError) as disabled:
        _buy([])
    assert disabled.value.code == "PAYMENTS_DISABLED"
    assert disabled.value.status == 503


def test_checkout_snapshots_the_price_and_sends_whole_cents(stripe_on: list[httpx.Request]) -> None:
    purchase = _buy(stripe_on)
    assert purchase.fibon_atomic == 10_000_000 * 10_000 // 30_000
    assert purchase.price_micro_usd_per_fibon == 30_000
    assert purchase.checkout_url == "https://checkout.stripe.test/cs_test_1"
    form = dict(httpx.QueryParams(stripe_on[0].content.decode("ascii")))
    assert form["line_items[0][price_data][unit_amount]"] == "1000"
    assert form["metadata[purchase_id]"] == purchase.id
    assert form["success_url"].startswith("https://app.example.test/billing?")
    assert _buy(stripe_on).id == purchase.id
    assert len(stripe_on) == 1


@pytest.mark.parametrize("amount", [4_990_000, 500_010_000, 10_000_001])
def test_amount_outside_limits_or_not_whole_cents_is_rejected(
    stripe_on: list[httpx.Request], amount: int
) -> None:
    with pytest.raises(stripe_checkout.PaymentError) as rejected:
        _buy(stripe_on, amount=amount)
    assert rejected.value.status == 422
    assert stripe_on == []


def test_signed_webhook_credits_once_and_replay_is_a_no_op(stripe_on: list[httpx.Request]) -> None:
    purchase = _buy(stripe_on)
    payload = _event(purchase.id)
    first = stripe_checkout.handle_webhook(payload, _signed(payload))
    assert first.credited is True
    assert _paid_balance() == purchase.fibon_atomic == 3_333_333
    replay = stripe_checkout.handle_webhook(payload, _signed(payload))
    assert replay.handled is True
    assert replay.credited is False
    assert _paid_balance() == purchase.fibon_atomic


def test_price_change_after_checkout_does_not_change_the_credit(stripe_on: list[httpx.Request]) -> None:
    purchase = _buy(stripe_on)
    ps.apply_update({"fibon_price_micro_usd": 10_000}, actor="ops@example.com", mfa_verified=True)
    payload = _event(purchase.id)
    stripe_checkout.handle_webhook(payload, _signed(payload))
    assert _paid_balance() == 3_333_333


def test_bad_signature_and_wrong_amount_credit_nothing(stripe_on: list[httpx.Request]) -> None:
    purchase = _buy(stripe_on)
    payload = _event(purchase.id)
    with pytest.raises(stripe_checkout.PaymentError) as bad_signature:
        stripe_checkout.handle_webhook(payload, _signed(payload, secret="whsec_other"))  # noqa: S106
    assert bad_signature.value.status == 400
    with pytest.raises(stripe_checkout.PaymentError) as missing:
        stripe_checkout.handle_webhook(payload, None)
    assert missing.value.code == "WEBHOOK_SIGNATURE_INVALID"
    with pytest.raises(stripe_checkout.PaymentError):
        stripe_checkout.handle_webhook(payload, "t=abc,v1=zz")
    underpaid = _event(purchase.id, amount_cents=999)
    with pytest.raises(stripe_checkout.PaymentError) as mismatch:
        stripe_checkout.handle_webhook(underpaid, _signed(underpaid))
    assert mismatch.value.code == "PURCHASE_AMOUNT_MISMATCH"
    assert _paid_balance() == 0


def test_unrelated_events_are_acknowledged_without_credit(stripe_on: list[httpx.Request]) -> None:
    payload = json.dumps({"type": "invoice.paid", "data": {"object": {}}}).encode("utf-8")
    outcome = stripe_checkout.handle_webhook(payload, _signed(payload))
    assert outcome.handled is False
    assert _paid_balance() == 0
