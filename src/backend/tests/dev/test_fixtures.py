from __future__ import annotations

from uuid import UUID

import pytest
from edgemint.dev import fixtures


def test_portal_workspace_starts_with_the_monthly_free_fibon_only() -> None:
    from edgemint.economy.fibonai_token import cached_economy

    atomic = fixtures.fibonai_available(fixtures.DEV_WORKSPACE_PRIMARY)
    assert atomic == 1_500 * cached_economy().atomic_units_per_token


def test_dev_workspaces_include_primary_and_staging() -> None:
    workspace_ids = {item["id"] for item in fixtures.dev_workspaces()}
    assert str(fixtures.DEV_WORKSPACE_PRIMARY) in workspace_ids
    assert str(fixtures.DEV_WORKSPACE_STAGING) in workspace_ids


def test_dev_tasks_vary_by_workspace(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fixtures, "_reconcile_worker_pending_tasks", lambda: [])
    fixtures._created_tasks.pop(fixtures.DEV_WORKSPACE_PRIMARY, None)
    fixtures._created_tasks.pop(fixtures.DEV_WORKSPACE_STAGING, None)
    primary = fixtures.dev_tasks(fixtures.DEV_WORKSPACE_PRIMARY)
    staging = fixtures.dev_tasks(fixtures.DEV_WORKSPACE_STAGING)
    assert len(primary["items"]) >= 3
    assert len(staging["items"]) == 1
    assert {item["lifecycleStatus"] for item in primary["items"]} >= {"running", "queued", "succeeded"}
    assert staging["items"][0]["id"] == "tsk_dev_staging_draft"


def test_private_signup_workspace_starts_empty_and_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fixtures, "_reconcile_worker_pending_tasks", lambda: [])
    workspace_id = UUID(int=91)
    fixtures.forget_private_workspace(workspace_id)
    fixtures.register_private_workspace(workspace_id)
    tasks = fixtures.dev_tasks(workspace_id)
    balance = fixtures.dev_credit_balance(workspace_id)
    assert tasks["items"] == []
    assert balance["status"] == "ready"
    assert balance["availableFibonAtomic"] > 0
    fixtures.forget_private_workspace(workspace_id)


def test_dev_task_lookup() -> None:
    task = fixtures.dev_task(fixtures.DEV_WORKSPACE_PRIMARY, "tsk_dev_nlp_done")
    assert task is not None
    assert task["executionStatus"] == "completed"
    assert fixtures.dev_task(fixtures.DEV_WORKSPACE_PRIMARY, "missing") is None


def test_wallets_are_the_builtin_free_and_paid_wallets_only() -> None:
    listed = fixtures.dev_wallets(fixtures.DEV_WORKSPACE_PRIMARY)["items"]
    assert [item["id"] for item in listed] == ["wal_free_monthly", "wal_paid"]
    assert all(item["builtin"] for item in listed)
    assert not hasattr(fixtures, "add_dev_wallet")
    assert sum(item["availableFibonAtomic"] for item in listed) == fixtures.fibonai_available(
        fixtures.DEV_WORKSPACE_PRIMARY
    )


def test_dev_billing_payloads() -> None:
    usage = fixtures.dev_usage(fixtures.DEV_WORKSPACE_PRIMARY)
    balance = fixtures.dev_credit_balance(fixtures.DEV_WORKSPACE_PRIMARY)
    invoices = fixtures.dev_invoices(fixtures.DEV_WORKSPACE_PRIMARY)
    assert usage["status"] == "ready"
    assert usage["computeFibonAtomic"] >= 0
    assert balance["availableFibonAtomic"] == fixtures.fibonai_available(fixtures.DEV_WORKSPACE_PRIMARY)
    assert balance["reservedFibonAtomic"] == fixtures.fibonai_reserved(fixtures.DEV_WORKSPACE_PRIMARY)
    assert "availableMicroEur" not in balance
    assert "computeMicroEur" not in usage
    assert isinstance(invoices["items"], list)


def test_dev_principal_constant() -> None:
    assert fixtures.is_dev_principal(fixtures.DEV_PRINCIPAL_ID)
    assert not fixtures.is_dev_principal(UUID(int=99))


def test_issued_api_key_authenticates_tasks_until_revoked() -> None:
    workspace_id = UUID(int=42)
    fixtures.api_key_directory.forget_workspace(workspace_id)
    created = fixtures.issue_dev_api_key(workspace_id, name=" Partner ")
    assert created["name"] == "Partner"
    assert created["secret"].startswith("emk_")
    assert created["prefix"] == created["secret"][:11]
    assert created["scopes"] == ["customer.tasks:read", "customer.tasks:write"]

    listed = fixtures.dev_api_keys(workspace_id)
    published = next(item for item in listed["items"] if item["id"] == created["id"])
    assert "secret" not in published
    assert "secretHash" not in published

    authenticated = fixtures.authenticate_dev_api_key(created["secret"])
    assert authenticated is not None
    assert authenticated["workspaceId"] == workspace_id
    assert fixtures.authenticate_dev_api_key(created["secret"] + "x") is None
    assert fixtures.authenticate_dev_api_key("") is None

    revoked = fixtures.revoke_dev_api_key(workspace_id, created["id"])
    assert revoked is not None
    assert revoked["status"] == "revoked"
    assert fixtures.authenticate_dev_api_key(created["secret"]) is None
    with pytest.raises(ValueError, match="API_KEY_NAME_INVALID"):
        fixtures.issue_dev_api_key(workspace_id, name="   ")
    fixtures.api_key_directory.forget_workspace(workspace_id)
