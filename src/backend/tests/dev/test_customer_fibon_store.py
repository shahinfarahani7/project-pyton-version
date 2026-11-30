"""Portal FIBON wallets: free-first draw, monthly reset, one settlement, balanced journal."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import patch
from uuid import UUID

import pytest
from edgemint.billing.customer_fibon_store import MemoryFibonStore
from edgemint.billing.fibon_wallet_rules import FREE_MONTHLY, PAID, WalletPair, WalletState
from edgemint.dev import fixtures
from edgemint.economy.fibonai_token import AcceptedTaskQuote, quote_accepted_task

NOV = datetime(2026, 11, 14, tzinfo=UTC)
DEC = datetime(2026, 12, 2, tzinfo=UTC)
ALLOWANCE = 1_500 * 10_000
QUOTE = AcceptedTaskQuote(1, 400_000, 300_000, 100_000)


def _balanced(store: MemoryFibonStore, workspace_id: UUID) -> None:
    for posting in store.journal(workspace_id):
        assert type(posting.amount) is int and posting.amount > 0
        assert posting.debit != posting.credit


def test_new_workspace_gets_the_monthly_free_allowance_and_no_paid_credit() -> None:
    store = MemoryFibonStore()
    workspace_id = UUID(int=31)
    balance = store.balance(workspace_id, monthly_allowance=ALLOWANCE, now=NOV)
    assert balance.free_available == ALLOWANCE
    assert balance.paid_available == 0
    assert balance.period_month == "2026-11"
    rows = {row["kind"]: row for row in store.wallets(workspace_id, monthly_allowance=ALLOWANCE, now=NOV)}
    assert rows[FREE_MONTHLY]["expires"] is True
    assert rows[PAID]["expires"] is False
    assert store.balance(workspace_id, monthly_allowance=ALLOWANCE, now=NOV).free_available == ALLOWANCE


def test_unused_free_credit_expires_at_month_end_and_paid_credit_carries_over() -> None:
    store = MemoryFibonStore()
    workspace_id = UUID(int=32)
    store.grant(
        workspace_id,
        amount_atomic=50_000,
        reason="support",
        granted_by="ops@example.com",
        idempotency_key="grant-key-0000000001",
        monthly_allowance=ALLOWANCE,
        now=NOV,
    )
    store.reserve(workspace_id, "tsk_a", QUOTE, monthly_allowance=ALLOWANCE, now=NOV)
    december = store.balance(workspace_id, monthly_allowance=ALLOWANCE, now=DEC)
    assert december.free_available == ALLOWANCE
    assert december.paid_available == 50_000
    expired = [p for p in store.journal(workspace_id) if p.entry_kind == "expire"]
    assert [p.amount for p in expired] == [ALLOWANCE - QUOTE.charge_atomic]
    _balanced(store, workspace_id)


def test_tasks_draw_free_credit_before_paid_credit() -> None:
    store = MemoryFibonStore()
    workspace_id = UUID(int=33)
    allowance = 600_000
    store.grant(
        workspace_id,
        amount_atomic=1_000_000,
        reason="support",
        granted_by="ops@example.com",
        idempotency_key="grant-key-0000000002",
        monthly_allowance=allowance,
        now=NOV,
    )
    first = store.reserve(workspace_id, "tsk_1", QUOTE, monthly_allowance=allowance, now=NOV)
    second = store.reserve(workspace_id, "tsk_2", QUOTE, monthly_allowance=allowance, now=NOV)
    assert (first.free_atomic, first.paid_atomic) == (400_000, 0)
    assert (second.free_atomic, second.paid_atomic) == (200_000, 200_000)
    balance = store.balance(workspace_id, monthly_allowance=allowance, now=NOV)
    assert balance.free_available == 0
    assert balance.paid_available == 800_000
    assert balance.reserved == 800_000


def test_release_returns_credit_and_free_credit_from_an_old_month_expires() -> None:
    store = MemoryFibonStore()
    workspace_id = UUID(int=34)
    store.reserve(workspace_id, "tsk_nov", QUOTE, monthly_allowance=ALLOWANCE, now=NOV)
    store.reserve(workspace_id, "tsk_nov_2", QUOTE, monthly_allowance=ALLOWANCE, now=NOV)
    released = store.settle(workspace_id, "tsk_nov", "cancelled", monthly_allowance=ALLOWANCE, now=NOV)
    assert released is not None and released.status == "released"
    assert store.balance(workspace_id, monthly_allowance=ALLOWANCE, now=NOV).free_available == (
        ALLOWANCE - QUOTE.charge_atomic
    )
    late = store.settle(workspace_id, "tsk_nov_2", "failed", monthly_allowance=ALLOWANCE, now=DEC)
    assert late is not None and late.status == "released"
    december = store.balance(workspace_id, monthly_allowance=ALLOWANCE, now=DEC)
    assert december.free_available == ALLOWANCE
    assert december.reserved == 0
    _balanced(store, workspace_id)


def test_settling_twice_posts_once_and_unknown_status_keeps_the_hold() -> None:
    store = MemoryFibonStore()
    workspace_id = UUID(int=35)
    store.reserve(workspace_id, "tsk_s", QUOTE, monthly_allowance=ALLOWANCE, now=NOV)
    assert store.settle(workspace_id, "tsk_s", "running", monthly_allowance=ALLOWANCE, now=NOV) is None
    spent = store.settle(workspace_id, "tsk_s", "succeeded", monthly_allowance=ALLOWANCE, now=NOV)
    assert spent is not None and spent.status == "spent"
    entries = len(store.journal(workspace_id))
    again = store.settle(workspace_id, "tsk_s", "failed", monthly_allowance=ALLOWANCE, now=NOV)
    assert again is not None and again.status == "spent"
    assert len(store.journal(workspace_id)) == entries
    assert store.spent_in_period(workspace_id, "2026-11") == QUOTE.charge_atomic
    assert store.invoices(workspace_id)[0]["status"] == "paid"


def test_empty_balance_and_bad_split_do_not_move_funds() -> None:
    store = MemoryFibonStore()
    workspace_id = UUID(int=36)
    with pytest.raises(ValueError, match="INSUFFICIENT_FIBONAI"):
        store.reserve(workspace_id, "tsk_e", QUOTE, monthly_allowance=0, now=NOV)
    with pytest.raises(ValueError, match="BILLING_SPLIT_MISMATCH"):
        store.reserve(
            workspace_id, "tsk_b", AcceptedTaskQuote(1, 10, 3, 3), monthly_allowance=ALLOWANCE, now=NOV
        )
    assert store.reservation("tsk_e") is None
    assert store.reservation("tsk_b") is None
    assert store.journal(workspace_id) == []


def test_unknown_billable_state_skips_the_monthly_roll() -> None:
    store = MemoryFibonStore()
    workspace_id = UUID(int=37)
    balance = store.balance(workspace_id, monthly_allowance=None, now=NOV)
    assert balance.available == 0
    assert balance.period_month == ""
    assert store.balance(workspace_id, monthly_allowance=ALLOWANCE, now=NOV).free_available == ALLOWANCE


def test_grant_is_idempotent_integer_only_and_needs_a_reason() -> None:
    store = MemoryFibonStore()
    workspace_id = UUID(int=38)
    args = {
        "amount_atomic": 20_000,
        "reason": "goodwill",
        "granted_by": "ops@example.com",
        "idempotency_key": "grant-key-0000000003",
        "monthly_allowance": 0,
        "now": NOV,
    }
    first = store.grant(workspace_id, **args)
    replay = store.grant(workspace_id, **args)
    assert first.created is True
    assert replay.created is False
    assert store.balance(workspace_id, monthly_allowance=0, now=NOV).paid_available == 20_000
    with pytest.raises(ValueError, match="IDEMPOTENCY_KEY_REUSED"):
        store.grant(workspace_id, **{**args, "amount_atomic": 30_000})
    with pytest.raises(ValueError, match="amount_MUST_BE_INT"):
        store.grant(workspace_id, **{**args, "amount_atomic": 1.5, "idempotency_key": "grant-key-0000000004"})
    with pytest.raises(ValueError, match="GRANT_REASON_INVALID"):
        store.grant(workspace_id, **{**args, "reason": " ", "idempotency_key": "grant-key-0000000005"})


def test_wallet_rules_reject_an_unbalanced_wallet() -> None:
    pair = WalletPair(WalletState(FREE_MONTHLY, available=5, funded=4), WalletState(PAID))
    with pytest.raises(ValueError, match="BILLING_INVARIANT"):
        pair.check()


def test_signup_workspace_gets_monthly_free_fibon_and_no_signup_grant() -> None:
    workspace_id = UUID(int=39)
    fixtures.register_private_workspace(workspace_id)
    try:
        balance = fixtures.dev_credit_balance(workspace_id)
        assert balance["freeAvailableFibonAtomic"] == ALLOWANCE
        assert balance["paidAvailableFibonAtomic"] == 0
        assert balance["availableFibonAtomic"] == ALLOWANCE
        assert balance["monthlyFreeFibonAtomic"] == ALLOWANCE
    finally:
        fixtures.forget_private_workspace(workspace_id)


def test_task_uses_the_quote_in_force_when_it_was_created() -> None:
    from edgemint.billing.platform_settings import apply_update

    workspace_id = fixtures.DEV_WORKSPACE_STAGING
    with patch("edgemint.dev.assignment_bridge.enqueue_assignment_for_worker", return_value={}):
        before = fixtures.create_dev_task(workspace_id, task_type="text.summarize", input_text="hello")
        apply_update(
            {"task_price_atomic": 500_000, "task_reward_atomic": 350_000},
            actor="ops@example.com",
            mfa_verified=True,
        )
        after = fixtures.create_dev_task(workspace_id, task_type="text.summarize", input_text="hello")
    default = quote_accepted_task()
    assert before["fibonaiChargeAtomic"] == default.charge_atomic
    assert before["fibonaiWorkerRewardAtomic"] == default.worker_reward_atomic
    assert after["fibonaiChargeAtomic"] == 500_000
    assert after["fibonaiWorkerRewardAtomic"] == 350_000
    assert after["fibonaiTreasuryAtomic"] == 150_000
    reservation = fixtures.fibonai_reservation(before["id"])
    assert reservation is not None
    assert reservation.charge_atomic == default.charge_atomic
    assert reservation.worker_reward_atomic == default.worker_reward_atomic
