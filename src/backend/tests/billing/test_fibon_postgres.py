"""FIBON wallets, purchases, settings and app grants against a real PostgreSQL schema.

Skipped unless EDGEMINT_DATABASE_URL points at a database migrated through 051. Every test
creates its own organization, workspace and principals, so a shared scratch database is safe.
"""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from edgemint.building_blocks.settings import get_settings
from edgemint.economy.fibonai_token import AcceptedTaskQuote

pytestmark = pytest.mark.skipif(
    not os.environ.get("EDGEMINT_DATABASE_URL"), reason="PostgreSQL not available"
)

NOV = datetime(2026, 11, 14, tzinfo=UTC)
DEC = datetime(2026, 12, 2, tzinfo=UTC)
ALLOWANCE = 1_500 * 10_000
QUOTE = AcceptedTaskQuote(1, 400_000, 300_000, 100_000)


def _short(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:20]}"


def _sql(statement: str, params: dict[str, object]) -> object:
    from edgemint.building_blocks.sync_database import sync_transaction
    from sqlalchemy import text

    with sync_transaction() as connection:
        result = connection.execute(text(statement), params)
        return result.first() if result.returns_rows else None


def _principal(principal_type: str = "user") -> UUID:
    row = _sql(
        "INSERT INTO public.principals (subject, principal_type) VALUES (:s, :t) RETURNING id",
        {"s": _short("sub"), "t": principal_type},
    )
    return UUID(str(row.id))  # type: ignore[attr-defined]


def _workspace() -> UUID:
    org = _sql(
        """
        INSERT INTO public.organizations (public_id, name, status)
        VALUES (:p, 'Test org', 'active') RETURNING id
        """,
        {"p": _short("org")},
    )
    row = _sql(
        """
        INSERT INTO public.workspaces (organization_id, public_id, name, status, data_region)
        VALUES (:org, :p, 'Test workspace', 'active', 'eu') RETURNING id
        """,
        {"org": org.id, "p": _short("ws")},  # type: ignore[attr-defined]
    )
    return UUID(str(row.id))  # type: ignore[attr-defined]


def _local_account(principal_id: UUID, workspace_id: UUID, audience: str) -> str:
    email = f"{uuid4().hex[:12]}@example.com"
    _sql(
        """
        INSERT INTO public.dev_local_accounts (email, principal_id, workspace_id, password_hash, audience)
        VALUES (:e, :p, :w, '\\x00'::bytea, :a)
        """,
        {"e": email, "p": principal_id, "w": workspace_id, "a": audience},
    )
    return email


def _device(points: list[int]) -> tuple[UUID, str]:
    worker_principal = _principal("worker")
    worker = _sql(
        """
        INSERT INTO public.workers (principal_id, public_id, status, reliability_bps)
        VALUES (:p, :pub, 'active', 9000) RETURNING id
        """,
        {"p": worker_principal, "pub": _short("wrk")},
    )
    public_id = _short("dev")
    device = _sql(
        """
        INSERT INTO public.worker_devices (
          worker_id, public_id, platform, app_version, runtime_abi, device_tier,
          attestation_status, attestation_expires_at_utc, status
        )
        VALUES (:w, :pub, 'android', '5.0.12', 'arm64', 'B', 'verified', now() + interval '1 day', 'active')
        RETURNING id
        """,
        {"w": worker.id, "pub": public_id},  # type: ignore[attr-defined]
    )
    for index, value in enumerate(points):
        _sql(
            """
            INSERT INTO public.worker_fibonai_credits (worker_device_id, task_id, points)
            VALUES (:d, :t, :p)
            """,
            {"d": device.id, "t": f"tsk_{index}_{uuid4().hex[:8]}", "p": value},  # type: ignore[attr-defined]
        )
    return UUID(str(device.id)), public_id  # type: ignore[attr-defined]


@pytest.fixture
def sql_store():  # type: ignore[no-untyped-def]
    from edgemint.billing.customer_fibon_store import SqlFibonStore

    assert get_settings().database_url
    return SqlFibonStore()


def test_wallets_free_first_settlement_and_month_roll_in_postgres(sql_store) -> None:  # type: ignore[no-untyped-def]
    workspace_id = _workspace()
    balance = sql_store.balance(workspace_id, monthly_allowance=600_000, now=NOV)
    assert (balance.free_available, balance.paid_available, balance.period_month) == (600_000, 0, "2026-11")

    grant = sql_store.grant(
        workspace_id,
        amount_atomic=1_000_000,
        reason="support",
        granted_by="ops@example.com",
        idempotency_key=_short("grant-key"),
        monthly_allowance=600_000,
        now=NOV,
    )
    replay = sql_store.grant(
        workspace_id,
        amount_atomic=1_000_000,
        reason="support",
        granted_by="ops@example.com",
        idempotency_key=grant.idempotency_key,
        monthly_allowance=600_000,
        now=NOV,
    )
    assert grant.created is True and replay.created is False and replay.id == grant.id
    with pytest.raises(ValueError, match="IDEMPOTENCY_KEY_REUSED"):
        sql_store.grant(
            workspace_id,
            amount_atomic=5,
            reason="support",
            granted_by="ops@example.com",
            idempotency_key=grant.idempotency_key,
            monthly_allowance=600_000,
            now=NOV,
        )

    first = sql_store.reserve(workspace_id, _short("tsk"), QUOTE, monthly_allowance=600_000, now=NOV)
    second = sql_store.reserve(workspace_id, _short("tsk"), QUOTE, monthly_allowance=600_000, now=NOV)
    assert (first.free_atomic, first.paid_atomic) == (400_000, 0)
    assert (second.free_atomic, second.paid_atomic) == (200_000, 200_000)
    with pytest.raises(ValueError, match="BILLING_TASK_EXISTS"):
        sql_store.reserve(workspace_id, first.task_id, QUOTE, monthly_allowance=600_000, now=NOV)

    settled = sql_store.settle(workspace_id, first.task_id, "succeeded", monthly_allowance=600_000, now=NOV)
    again = sql_store.settle(workspace_id, first.task_id, "succeeded", monthly_allowance=600_000, now=NOV)
    assert settled is not None and settled.status == "spent"
    assert again is not None and again.settled_at == settled.settled_at
    assert sql_store.spent_in_period(workspace_id, "2026-11") == 400_000

    sql_store.settle(workspace_id, second.task_id, "failed", monthly_allowance=600_000, now=DEC)
    december = sql_store.balance(workspace_id, monthly_allowance=600_000, now=DEC)
    # The free part of the failed hold belonged to November and expires; the paid part returns.
    assert december.free_available == 600_000
    assert december.paid_available == 1_000_000
    assert december.reserved == 0
    assert {row["kind"] for row in sql_store.wallets(workspace_id, monthly_allowance=600_000, now=DEC)} == {
        "free_monthly",
        "paid",
    }
    statuses = {item["status"] for item in sql_store.invoices(workspace_id)}
    assert statuses <= {"open", "paid", "void"} and "paid" in statuses


def test_unknown_billable_state_does_not_close_the_month_in_postgres(sql_store) -> None:  # type: ignore[no-untyped-def]
    workspace_id = _workspace()
    sql_store.balance(workspace_id, monthly_allowance=ALLOWANCE, now=NOV)
    untouched = sql_store.balance(workspace_id, monthly_allowance=None, now=DEC)
    assert (untouched.free_available, untouched.period_month) == (ALLOWANCE, "2026-11")


def test_stripe_purchase_credits_paid_wallet_once_in_postgres(sql_store) -> None:  # type: ignore[no-untyped-def]
    workspace_id = _workspace()
    principal_id = _principal()
    purchase = sql_store.create_purchase(
        workspace_id,
        principal_id=principal_id,
        amount_micro_usd=10_000_000,
        price_micro_usd_per_fibon=30_000,
        fibon_atomic=3_333_333,
        idempotency_key=_short("purchase-key"),
    )
    assert purchase.status == "pending"
    session_id = _short("cs_test")
    sql_store.attach_checkout(
        purchase.id, stripe_session_id=session_id, checkout_url="https://checkout.stripe.test/x"
    )
    with pytest.raises(ValueError, match="PURCHASE_AMOUNT_MISMATCH"):
        sql_store.complete_purchase(
            purchase.id,
            stripe_session_id=session_id,
            amount_micro_usd=9_990_000,
            monthly_allowance=0,
            now=NOV,
        )
    done, credited = sql_store.complete_purchase(
        purchase.id, stripe_session_id=session_id, amount_micro_usd=10_000_000, monthly_allowance=0, now=NOV
    )
    replay, credited_again = sql_store.complete_purchase(
        purchase.id, stripe_session_id=session_id, amount_micro_usd=10_000_000, monthly_allowance=0, now=NOV
    )
    assert credited is True and credited_again is False
    assert done.status == replay.status == "paid"
    assert sql_store.balance(workspace_id, monthly_allowance=0, now=NOV).paid_available == 3_333_333
    assert sql_store.purchase(purchase.id).checkout_url == "https://checkout.stripe.test/x"


def test_settings_persist_with_history_and_encrypted_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    from cryptography.fernet import Fernet
    from edgemint.billing import platform_settings as ps

    monkeypatch.setenv("EDGEMINT_SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    get_settings.cache_clear()
    try:
        before = ps.current_settings()
        price = (before.fibon_price_micro_usd or 30_000) + 1
        ps.apply_update({"fibon_price_micro_usd": price}, actor="ops@example.com", mfa_verified=False)
        with pytest.raises(ps.PlatformSettingsError, match="MFA_REQUIRED"):
            ps.apply_update(
                {"stripe_webhook_secret": "whsec_abcd1234"}, actor="ops@example.com", mfa_verified=False
            )
        ps.apply_update(
            {"stripe_webhook_secret": "whsec_abcd1234"}, actor="ops@example.com", mfa_verified=True
        )
        ps.invalidate_settings_cache()
        after = ps.current_settings()
        assert after.fibon_price_micro_usd == price
        view = ps.public_view(after)
        assert view["stripeWebhookSecret"] == {"configured": True, "last4": "1234"}
        assert "whsec_abcd1234" not in str(view)
        assert ps.decrypt_secret(after, "stripe_webhook_secret") == "whsec_abcd1234"
        history = ps.settings_history(5)
        assert history[0]["key"] == "stripe_webhook_secret" and history[0]["newValue"] == {"changed": True}
        assert "whsec_abcd1234" not in str(history)
        assert any(item["key"] == "fibon_price_micro_usd" for item in history)
        if before.fibon_price_micro_usd is not None:
            ps.apply_update(
                {"fibon_price_micro_usd": before.fibon_price_micro_usd},
                actor="ops@example.com",
                mfa_verified=False,
            )
    finally:
        ps.invalidate_settings_cache()
        get_settings.cache_clear()


def test_app_account_link_balance_grants_and_admin_lists_in_postgres() -> None:
    from edgemint.billing import app_fibon
    from edgemint.building_blocks.database import dispose_engine, transaction
    from edgemint.operations import fibon_admin

    app_principal = _principal()
    portal_principal = _principal()
    app_workspace = _workspace()
    portal_workspace = _workspace()
    app_email = _local_account(app_principal, app_workspace, "app")
    portal_email = _local_account(portal_principal, portal_workspace, "portal")
    device_a, public_a = _device([300_000, 300_000])
    _device_b, public_b = _device([300_000])
    key = _short("app-grant-key")

    async def scenario() -> None:
        try:
            async with transaction(isolation="READ COMMITTED") as connection:
                assert await app_fibon.is_app_account(connection, app_principal)
                assert not await app_fibon.is_app_account(connection, portal_principal)
                assert await app_fibon.link_device(
                    connection, device_public_id=public_a, principal_id=app_principal
                )
                assert await app_fibon.link_device(
                    connection, device_public_id=public_b, principal_id=app_principal
                )
                assert await app_fibon.account_for_device_id(connection, device_a) == app_principal
                grant, created = await app_fibon.grant_app_fibon(
                    connection,
                    principal_id=app_principal,
                    amount_atomic=1_000_000,
                    reason="bonus",
                    granted_by="ops@example.com",
                    idempotency_key=key,
                )
                _, replayed = await app_fibon.grant_app_fibon(
                    connection,
                    principal_id=app_principal,
                    amount_atomic=1_000_000,
                    reason="bonus",
                    granted_by="ops@example.com",
                    idempotency_key=key,
                )
                assert created is True and replayed is False and grant["amountAtomic"] == 1_000_000
                balance = await app_fibon.account_balance(connection, app_principal)
                assert balance["taskCreditsAtomic"] == 900_000
                assert balance["grantsAtomic"] == 1_000_000
                assert balance["points"] == 1_900_000
                assert balance["deviceCount"] == 2
                apps = {item["email"]: item for item in await app_fibon.list_app_accounts(connection)}
                assert apps[app_email]["balanceAtomic"] == 1_900_000
                assert portal_email not in apps
                portals = {item["email"] for item in await fibon_admin.list_portal_users(connection)}
                assert portal_email in portals and app_email not in portals
                assert await fibon_admin.portal_workspace_exists(connection, portal_workspace)
                assert not await fibon_admin.portal_workspace_exists(connection, app_workspace)
        finally:
            await dispose_engine()

    asyncio.run(scenario())
