"""Customer-portal FIBON credit: reservations, settlement, grants and Stripe purchases.

``fibon_store()`` returns the Postgres store when a database is configured and an in-memory
store otherwise (unit tests, local runs without a database). Both apply the same rules from
``fibon_wallet_rules``. All amounts are integers.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Protocol, TypeVar
from uuid import UUID

from edgemint.billing.fibon_wallet_rules import (
    FREE_MONTHLY,
    PAID,
    RELEASE_STATUSES,
    WalletPair,
    WalletState,
    month_of,
    wallet_row,
    whole,
)
from edgemint.building_blocks.sync_database import sync_database_configured, sync_transaction
from edgemint.economy.fibonai_token import AcceptedTaskQuote

T = TypeVar("T")
MAX_REASON_LENGTH = 500
MAX_IDEMPOTENCY_KEY_LENGTH = 128


@dataclass(frozen=True, slots=True)
class Reservation:
    task_id: str
    workspace_id: UUID
    difficulty_grade: int
    charge_atomic: int
    worker_reward_atomic: int
    treasury_atomic: int
    free_atomic: int
    paid_atomic: int
    free_period_month: str | None
    status: str
    created_at: datetime
    settled_at: datetime | None = None

    def invoice(self) -> dict[str, Any]:
        created = self.created_at.astimezone(UTC).isoformat()
        return {
            "id": f"inv_{self.task_id.removeprefix('tsk_')}",
            "status": {"reserved": "open", "spent": "paid", "released": "void"}[self.status],
            "amountFibonAtomic": self.charge_atomic,
            "taskId": self.task_id,
            "period": created[:7],
            "dueDate": created[:10],
            "createdAt": created,
        }


@dataclass(frozen=True, slots=True)
class Balance:
    free_available: int
    paid_available: int
    reserved: int
    period_month: str

    @property
    def available(self) -> int:
        return self.free_available + self.paid_available


@dataclass(frozen=True, slots=True)
class Grant:
    id: str
    workspace_id: UUID
    amount_atomic: int
    reason: str
    granted_by: str
    idempotency_key: str
    created: bool


@dataclass(frozen=True, slots=True)
class Purchase:
    id: str
    workspace_id: UUID
    principal_id: UUID
    amount_micro_usd: int
    price_micro_usd_per_fibon: int
    fibon_atomic: int
    status: str
    idempotency_key: str
    stripe_session_id: str | None = None
    checkout_url: str | None = None

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "status": self.status,
            "amountMicroUsd": self.amount_micro_usd,
            "priceMicroUsdPerFibon": self.price_micro_usd_per_fibon,
            "fibonAtomic": self.fibon_atomic,
            "checkoutUrl": self.checkout_url,
        }


class FibonStore(Protocol):
    def balance(self, workspace_id: UUID, *, monthly_allowance: int | None, now: datetime) -> Balance: ...

    def wallets(
        self, workspace_id: UUID, *, monthly_allowance: int | None, now: datetime
    ) -> list[dict[str, Any]]: ...

    def reserve(
        self,
        workspace_id: UUID,
        task_id: str,
        quote: AcceptedTaskQuote,
        *,
        monthly_allowance: int | None,
        now: datetime,
    ) -> Reservation: ...

    def settle(
        self, workspace_id: UUID, task_id: str, status: str, *, monthly_allowance: int | None, now: datetime
    ) -> Reservation | None: ...

    def reservation(self, task_id: str) -> Reservation | None: ...

    def invoices(self, workspace_id: UUID) -> list[dict[str, Any]]: ...

    def spent_in_period(self, workspace_id: UUID, period: str) -> int: ...

    def grant(
        self,
        workspace_id: UUID,
        *,
        amount_atomic: int,
        reason: str,
        granted_by: str,
        idempotency_key: str,
        monthly_allowance: int | None,
        now: datetime,
    ) -> Grant: ...

    def create_purchase(
        self,
        workspace_id: UUID,
        *,
        principal_id: UUID,
        amount_micro_usd: int,
        price_micro_usd_per_fibon: int,
        fibon_atomic: int,
        idempotency_key: str,
    ) -> Purchase: ...

    def attach_checkout(self, purchase_id: str, *, stripe_session_id: str, checkout_url: str) -> Purchase: ...

    def purchase(self, purchase_id: str) -> Purchase | None: ...

    def complete_purchase(
        self,
        purchase_id: str,
        *,
        stripe_session_id: str,
        amount_micro_usd: int,
        monthly_allowance: int | None,
        now: datetime,
    ) -> tuple[Purchase, bool]: ...

    def fail_purchase(self, purchase_id: str) -> Purchase | None: ...


def _task_id(task_id: str) -> str:
    if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 128:
        raise ValueError("BILLING_TASK_INVALID")
    return task_id


def _grant_inputs(amount_atomic: int, reason: str, granted_by: str, idempotency_key: str) -> tuple[int, str]:
    amount = whole("amount", amount_atomic)
    if amount <= 0:
        raise ValueError("BILLING_AMOUNT_INVALID")
    cleaned = reason.strip() if isinstance(reason, str) else ""
    if not cleaned or len(cleaned) > MAX_REASON_LENGTH:
        raise ValueError("GRANT_REASON_INVALID")
    if not granted_by or not idempotency_key or len(idempotency_key) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise ValueError("IDEMPOTENCY_KEY_INVALID")
    return amount, cleaned


def _quote_split(quote: AcceptedTaskQuote) -> None:
    for name, value in (
        ("charge", quote.charge_atomic),
        ("workerReward", quote.worker_reward_atomic),
        ("treasury", quote.treasury_atomic),
    ):
        if whole(name, value) < 0:
            raise ValueError("NEGATIVE_INPUT")
    if quote.worker_reward_atomic + quote.treasury_atomic != quote.charge_atomic:
        raise ValueError("BILLING_SPLIT_MISMATCH")


def _balance(pair: WalletPair) -> Balance:
    return Balance(
        pair.free.available, pair.paid.available, pair.reserved_total(), pair.free.period_month or ""
    )


class MemoryFibonStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._pairs: dict[UUID, WalletPair] = {}
        self._reservations: dict[str, Reservation] = {}
        self._grants: dict[str, Grant] = {}
        self._purchases: dict[str, Purchase] = {}

    def forget_workspace(self, workspace_id: UUID) -> None:
        with self._lock:
            self._pairs.pop(workspace_id, None)
            for task_id in [
                key for key, row in self._reservations.items() if row.workspace_id == workspace_id
            ]:
                del self._reservations[task_id]

    def reset(self) -> None:
        with self._lock:
            self._pairs.clear()
            self._reservations.clear()
            self._grants.clear()
            self._purchases.clear()

    def journal(self, workspace_id: UUID) -> list[Any]:
        with self._lock:
            pair = self._pairs.get(workspace_id)
            return list(pair.postings) if pair is not None else []

    @contextmanager
    def _pair(self, workspace_id: UUID, monthly_allowance: int | None, now: datetime) -> Iterator[WalletPair]:
        with self._lock:
            pair = self._pairs.get(workspace_id) or WalletPair(WalletState(FREE_MONTHLY), WalletState(PAID))
            working = WalletPair(replace(pair.free), replace(pair.paid), list(pair.postings))
            if monthly_allowance is not None:
                working.roll_month(month_of(now), monthly_allowance)
            yield working
            working.check()
            self._pairs[workspace_id] = working

    def balance(self, workspace_id: UUID, *, monthly_allowance: int | None, now: datetime) -> Balance:
        with self._pair(workspace_id, monthly_allowance, now) as pair:
            return _balance(pair)

    def wallets(
        self, workspace_id: UUID, *, monthly_allowance: int | None, now: datetime
    ) -> list[dict[str, Any]]:
        with self._pair(workspace_id, monthly_allowance, now) as pair:
            return [wallet_row(pair.free), wallet_row(pair.paid)]

    def reserve(
        self,
        workspace_id: UUID,
        task_id: str,
        quote: AcceptedTaskQuote,
        *,
        monthly_allowance: int | None,
        now: datetime,
    ) -> Reservation:
        task = _task_id(task_id)
        _quote_split(quote)
        with self._lock:
            if task in self._reservations:
                raise ValueError("BILLING_TASK_EXISTS")
            with self._pair(workspace_id, monthly_allowance, now) as pair:
                free_take, paid_take = pair.reserve(task, quote.charge_atomic)
                row = Reservation(
                    task,
                    workspace_id,
                    quote.difficulty_grade,
                    quote.charge_atomic,
                    quote.worker_reward_atomic,
                    quote.treasury_atomic,
                    free_take,
                    paid_take,
                    pair.free.period_month,
                    "reserved",
                    now,
                )
            self._reservations[task] = row
            return row

    def settle(
        self, workspace_id: UUID, task_id: str, status: str, *, monthly_allowance: int | None, now: datetime
    ) -> Reservation | None:
        with self._lock:
            row = self._reservations.get(task_id)
            if row is None or row.workspace_id != workspace_id:
                return None
            if row.status != "reserved":
                return row
            if status != "succeeded" and status not in RELEASE_STATUSES:
                return None
            with self._pair(workspace_id, monthly_allowance, now) as pair:
                if status == "succeeded":
                    pair.spend(task_id, row.free_atomic, row.paid_atomic)
                else:
                    pair.release(task_id, row.free_atomic, row.paid_atomic, row.free_period_month)
            settled = replace(row, status="spent" if status == "succeeded" else "released", settled_at=now)
            self._reservations[task_id] = settled
            return settled

    def reservation(self, task_id: str) -> Reservation | None:
        with self._lock:
            return self._reservations.get(task_id)

    def invoices(self, workspace_id: UUID) -> list[dict[str, Any]]:
        with self._lock:
            rows = [row for row in self._reservations.values() if row.workspace_id == workspace_id]
        rows.sort(key=lambda row: row.created_at, reverse=True)
        return [row.invoice() for row in rows]

    def spent_in_period(self, workspace_id: UUID, period: str) -> int:
        with self._lock:
            return sum(
                row.charge_atomic
                for row in self._reservations.values()
                if row.workspace_id == workspace_id
                and row.status == "spent"
                and row.settled_at is not None
                and month_of(row.settled_at) == period
            )

    def grant(
        self,
        workspace_id: UUID,
        *,
        amount_atomic: int,
        reason: str,
        granted_by: str,
        idempotency_key: str,
        monthly_allowance: int | None,
        now: datetime,
    ) -> Grant:
        amount, cleaned = _grant_inputs(amount_atomic, reason, granted_by, idempotency_key)
        with self._lock:
            found = self._grants.get(idempotency_key)
            if found is not None:
                if found.workspace_id != workspace_id or found.amount_atomic != amount:
                    raise ValueError("IDEMPOTENCY_KEY_REUSED")
                return replace(found, created=False)
            with self._pair(workspace_id, monthly_allowance, now) as pair:
                pair.fund(PAID, amount, source="admin-grant")
            row = Grant(str(uuid.uuid4()), workspace_id, amount, cleaned, granted_by, idempotency_key, True)
            self._grants[idempotency_key] = row
            return row

    def create_purchase(
        self,
        workspace_id: UUID,
        *,
        principal_id: UUID,
        amount_micro_usd: int,
        price_micro_usd_per_fibon: int,
        fibon_atomic: int,
        idempotency_key: str,
    ) -> Purchase:
        with self._lock:
            for row in self._purchases.values():
                if row.workspace_id == workspace_id and row.idempotency_key == idempotency_key:
                    if row.amount_micro_usd != amount_micro_usd:
                        raise ValueError("IDEMPOTENCY_KEY_REUSED")
                    return row
            row = Purchase(
                str(uuid.uuid4()),
                workspace_id,
                principal_id,
                amount_micro_usd,
                price_micro_usd_per_fibon,
                fibon_atomic,
                "pending",
                idempotency_key,
            )
            self._purchases[row.id] = row
            return row

    def attach_checkout(self, purchase_id: str, *, stripe_session_id: str, checkout_url: str) -> Purchase:
        with self._lock:
            row = self._purchases[purchase_id]
            updated = replace(row, stripe_session_id=stripe_session_id, checkout_url=checkout_url)
            self._purchases[purchase_id] = updated
            return updated

    def purchase(self, purchase_id: str) -> Purchase | None:
        with self._lock:
            return self._purchases.get(purchase_id)

    def complete_purchase(
        self,
        purchase_id: str,
        *,
        stripe_session_id: str,
        amount_micro_usd: int,
        monthly_allowance: int | None,
        now: datetime,
    ) -> tuple[Purchase, bool]:
        with self._lock:
            row = self._purchases.get(purchase_id)
            if row is None:
                raise ValueError("PURCHASE_NOT_FOUND")
            _check_completion(row, stripe_session_id, amount_micro_usd)
            if row.status == "paid":
                return row, False
            with self._pair(row.workspace_id, monthly_allowance, now) as pair:
                pair.fund(PAID, row.fibon_atomic, source="stripe")
            paid = replace(row, status="paid", stripe_session_id=stripe_session_id)
            self._purchases[purchase_id] = paid
            return paid, True

    def fail_purchase(self, purchase_id: str) -> Purchase | None:
        with self._lock:
            row = self._purchases.get(purchase_id)
            if row is None or row.status != "pending":
                return row
            failed = replace(row, status="failed")
            self._purchases[purchase_id] = failed
            return failed


def _check_completion(row: Purchase, stripe_session_id: str, amount_micro_usd: int) -> None:
    if row.stripe_session_id is not None and row.stripe_session_id != stripe_session_id:
        raise ValueError("PURCHASE_SESSION_MISMATCH")
    if whole("amount", amount_micro_usd) != row.amount_micro_usd:
        raise ValueError("PURCHASE_AMOUNT_MISMATCH")
    if row.status == "failed":
        raise ValueError("PURCHASE_FAILED")


class SqlFibonStore:
    """Postgres store. Wallet rows are locked FOR UPDATE for every balance change.

    ``monthly_allowance=None`` means the caller cannot tell whether the workspace is billable, so the
    monthly roll is skipped instead of closing the month with no allowance.
    """

    def _locked_pair(
        self, connection: Any, workspace_id: UUID, monthly_allowance: int | None, now: datetime
    ) -> WalletPair:
        from sqlalchemy import text

        connection.execute(
            text(
                """
                INSERT INTO public.customer_fibon_wallets (workspace_id, kind)
                VALUES (:workspace_id, 'free_monthly'), (:workspace_id, 'paid')
                ON CONFLICT (workspace_id, kind) DO NOTHING
                """
            ),
            {"workspace_id": workspace_id},
        )
        rows = connection.execute(
            text(
                """
                SELECT kind, available_atomic, reserved_atomic, spent_atomic, expired_atomic,
                       funded_atomic, period_month
                FROM public.customer_fibon_wallets
                WHERE workspace_id = :workspace_id
                ORDER BY kind
                FOR UPDATE
                """
            ),
            {"workspace_id": workspace_id},
        ).all()
        states = {
            str(row.kind): WalletState(
                str(row.kind),
                int(row.available_atomic),
                int(row.reserved_atomic),
                int(row.spent_atomic),
                int(row.expired_atomic),
                int(row.funded_atomic),
                str(row.period_month) if row.period_month is not None else None,
            )
            for row in rows
        }
        pair = WalletPair(states[FREE_MONTHLY], states[PAID])
        if monthly_allowance is not None:
            pair.roll_month(month_of(now), monthly_allowance)
        return pair

    def _write_pair(self, connection: Any, workspace_id: UUID, pair: WalletPair) -> None:
        from sqlalchemy import text

        pair.check()
        for wallet in (pair.free, pair.paid):
            connection.execute(
                text(
                    """
                    UPDATE public.customer_fibon_wallets
                    SET available_atomic = :available, reserved_atomic = :reserved,
                        spent_atomic = :spent, expired_atomic = :expired, funded_atomic = :funded,
                        period_month = :period_month, updated_at_utc = CURRENT_TIMESTAMP
                    WHERE workspace_id = :workspace_id AND kind = :kind
                    """
                ),
                {
                    "available": wallet.available,
                    "reserved": wallet.reserved,
                    "spent": wallet.spent,
                    "expired": wallet.expired,
                    "funded": wallet.funded,
                    "period_month": wallet.period_month,
                    "workspace_id": workspace_id,
                    "kind": wallet.kind,
                },
            )
        if not pair.postings:
            return
        connection.execute(
            text(
                """
                INSERT INTO public.customer_fibon_journal (
                  workspace_id, entry_kind, debit_account, credit_account, amount_atomic, task_id, source
                )
                VALUES (:workspace_id, :entry_kind, :debit, :credit, :amount, :task_id, :source)
                """
            ),
            [
                {
                    "workspace_id": workspace_id,
                    "entry_kind": posting.entry_kind,
                    "debit": posting.debit,
                    "credit": posting.credit,
                    "amount": posting.amount,
                    "task_id": posting.task_id,
                    "source": posting.source,
                }
                for posting in pair.postings
            ],
        )

    def _with_pair(
        self,
        workspace_id: UUID,
        monthly_allowance: int | None,
        now: datetime,
        body: Callable[[Any, WalletPair], T],
    ) -> T:
        with sync_transaction() as connection:
            pair = self._locked_pair(connection, workspace_id, monthly_allowance, now)
            result = body(connection, pair)
            self._write_pair(connection, workspace_id, pair)
            return result

    def balance(self, workspace_id: UUID, *, monthly_allowance: int | None, now: datetime) -> Balance:
        return self._with_pair(workspace_id, monthly_allowance, now, lambda _c, pair: _balance(pair))

    def wallets(
        self, workspace_id: UUID, *, monthly_allowance: int | None, now: datetime
    ) -> list[dict[str, Any]]:
        return self._with_pair(
            workspace_id,
            monthly_allowance,
            now,
            lambda _c, pair: [wallet_row(pair.free), wallet_row(pair.paid)],
        )

    def reserve(
        self,
        workspace_id: UUID,
        task_id: str,
        quote: AcceptedTaskQuote,
        *,
        monthly_allowance: int | None,
        now: datetime,
    ) -> Reservation:
        from sqlalchemy import text

        task = _task_id(task_id)
        _quote_split(quote)

        def body(connection: Any, pair: WalletPair) -> Reservation:
            exists = connection.execute(
                text("SELECT 1 FROM public.customer_fibon_reservations WHERE task_id = :task_id"),
                {"task_id": task},
            ).first()
            if exists is not None:
                raise ValueError("BILLING_TASK_EXISTS")
            free_take, paid_take = pair.reserve(task, quote.charge_atomic)
            row = Reservation(
                task,
                workspace_id,
                quote.difficulty_grade,
                quote.charge_atomic,
                quote.worker_reward_atomic,
                quote.treasury_atomic,
                free_take,
                paid_take,
                pair.free.period_month,
                "reserved",
                now,
            )
            connection.execute(
                text(
                    """
                    INSERT INTO public.customer_fibon_reservations (
                      task_id, workspace_id, difficulty_grade, charge_atomic, worker_reward_atomic,
                      treasury_atomic, free_atomic, paid_atomic, free_period_month, status, created_at_utc
                    )
                    VALUES (
                      :task_id, :workspace_id, :grade, :charge, :reward, :treasury, :free, :paid,
                      :period, 'reserved', :now
                    )
                    """
                ),
                {
                    "task_id": task,
                    "workspace_id": workspace_id,
                    "grade": row.difficulty_grade,
                    "charge": row.charge_atomic,
                    "reward": row.worker_reward_atomic,
                    "treasury": row.treasury_atomic,
                    "free": free_take,
                    "paid": paid_take,
                    "period": row.free_period_month,
                    "now": now,
                },
            )
            return row

        return self._with_pair(workspace_id, monthly_allowance, now, body)

    def settle(
        self, workspace_id: UUID, task_id: str, status: str, *, monthly_allowance: int | None, now: datetime
    ) -> Reservation | None:
        from sqlalchemy import text

        if status != "succeeded" and status not in RELEASE_STATUSES:
            return self.reservation(task_id)

        def body(connection: Any, pair: WalletPair) -> Reservation | None:
            found = connection.execute(
                text(
                    f"{_RESERVATION_SELECT} "
                    "WHERE task_id = :task_id AND workspace_id = :workspace_id FOR UPDATE"
                ),
                {"task_id": task_id, "workspace_id": workspace_id},
            ).first()
            if found is None:
                return None
            row = _reservation_from_row(found)
            if row.status != "reserved":
                return row
            if status == "succeeded":
                pair.spend(task_id, row.free_atomic, row.paid_atomic)
            else:
                pair.release(task_id, row.free_atomic, row.paid_atomic, row.free_period_month)
            settled = replace(row, status="spent" if status == "succeeded" else "released", settled_at=now)
            connection.execute(
                text(
                    """
                    UPDATE public.customer_fibon_reservations
                    SET status = :status, settled_at_utc = :now
                    WHERE task_id = :task_id
                    """
                ),
                {"status": settled.status, "now": now, "task_id": task_id},
            )
            return settled

        return self._with_pair(workspace_id, monthly_allowance, now, body)

    def reservation(self, task_id: str) -> Reservation | None:
        from sqlalchemy import text

        with sync_transaction() as connection:
            found = connection.execute(
                text(f"{_RESERVATION_SELECT} WHERE task_id = :task_id"), {"task_id": task_id}
            ).first()
        return _reservation_from_row(found) if found is not None else None

    def invoices(self, workspace_id: UUID) -> list[dict[str, Any]]:
        from sqlalchemy import text

        with sync_transaction() as connection:
            rows = connection.execute(
                text(
                    f"{_RESERVATION_SELECT} WHERE workspace_id = :workspace_id "
                    "ORDER BY created_at_utc DESC LIMIT 200"
                ),
                {"workspace_id": workspace_id},
            ).all()
        return [_reservation_from_row(row).invoice() for row in rows]

    def spent_in_period(self, workspace_id: UUID, period: str) -> int:
        from sqlalchemy import text

        with sync_transaction() as connection:
            total = connection.execute(
                text(
                    """
                    SELECT COALESCE(SUM(charge_atomic), 0)
                    FROM public.customer_fibon_reservations
                    WHERE workspace_id = :workspace_id AND status = 'spent'
                      AND to_char(settled_at_utc AT TIME ZONE 'UTC', 'YYYY-MM') = :period
                    """
                ),
                {"workspace_id": workspace_id, "period": period},
            ).scalar_one()
        return int(total)

    def grant(
        self,
        workspace_id: UUID,
        *,
        amount_atomic: int,
        reason: str,
        granted_by: str,
        idempotency_key: str,
        monthly_allowance: int | None,
        now: datetime,
    ) -> Grant:
        from sqlalchemy import text

        amount, cleaned = _grant_inputs(amount_atomic, reason, granted_by, idempotency_key)

        def body(connection: Any, pair: WalletPair) -> Grant:
            inserted = connection.execute(
                text(
                    """
                    INSERT INTO public.customer_fibon_grants (
                      workspace_id, amount_atomic, reason, granted_by, idempotency_key
                    )
                    VALUES (:workspace_id, :amount, :reason, :granted_by, :key)
                    ON CONFLICT (idempotency_key) DO NOTHING
                    RETURNING id
                    """
                ),
                {
                    "workspace_id": workspace_id,
                    "amount": amount,
                    "reason": cleaned,
                    "granted_by": granted_by,
                    "key": idempotency_key,
                },
            ).first()
            if inserted is None:
                found = connection.execute(
                    text(
                        """
                        SELECT id, workspace_id, amount_atomic, reason, granted_by
                        FROM public.customer_fibon_grants WHERE idempotency_key = :key
                        """
                    ),
                    {"key": idempotency_key},
                ).one()
                if found.workspace_id != workspace_id or int(found.amount_atomic) != amount:
                    raise ValueError("IDEMPOTENCY_KEY_REUSED")
                return Grant(
                    str(found.id),
                    workspace_id,
                    amount,
                    str(found.reason),
                    str(found.granted_by),
                    idempotency_key,
                    False,
                )
            pair.fund(PAID, amount, source="admin-grant")
            return Grant(str(inserted.id), workspace_id, amount, cleaned, granted_by, idempotency_key, True)

        return self._with_pair(workspace_id, monthly_allowance, now, body)

    def create_purchase(
        self,
        workspace_id: UUID,
        *,
        principal_id: UUID,
        amount_micro_usd: int,
        price_micro_usd_per_fibon: int,
        fibon_atomic: int,
        idempotency_key: str,
    ) -> Purchase:
        from sqlalchemy import text

        with sync_transaction() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO public.customer_fibon_purchases (
                      workspace_id, principal_id, amount_micro_usd, price_micro_usd_per_fibon,
                      fibon_atomic, idempotency_key
                    )
                    VALUES (:workspace_id, :principal_id, :amount, :price, :fibon, :key)
                    ON CONFLICT (workspace_id, idempotency_key) DO NOTHING
                    """
                ),
                {
                    "workspace_id": workspace_id,
                    "principal_id": principal_id,
                    "amount": amount_micro_usd,
                    "price": price_micro_usd_per_fibon,
                    "fibon": fibon_atomic,
                    "key": idempotency_key,
                },
            )
            found = connection.execute(
                text(f"{_PURCHASE_SELECT} WHERE workspace_id = :workspace_id AND idempotency_key = :key"),
                {"workspace_id": workspace_id, "key": idempotency_key},
            ).one()
        row = _purchase_from_row(found)
        if row.amount_micro_usd != amount_micro_usd:
            raise ValueError("IDEMPOTENCY_KEY_REUSED")
        return row

    def attach_checkout(self, purchase_id: str, *, stripe_session_id: str, checkout_url: str) -> Purchase:
        from sqlalchemy import text

        with sync_transaction() as connection:
            found = connection.execute(
                text(
                    """
                    UPDATE public.customer_fibon_purchases
                    SET stripe_session_id = :session_id, checkout_url = :url
                    WHERE id = :id
                    RETURNING id, workspace_id, principal_id, amount_micro_usd, price_micro_usd_per_fibon,
                              fibon_atomic, status, idempotency_key, stripe_session_id, checkout_url
                    """
                ),
                {"session_id": stripe_session_id, "url": checkout_url, "id": UUID(purchase_id)},
            ).one()
        return _purchase_from_row(found)

    def purchase(self, purchase_id: str) -> Purchase | None:
        from sqlalchemy import text

        try:
            key = UUID(purchase_id)
        except ValueError:
            return None
        with sync_transaction() as connection:
            found = connection.execute(text(f"{_PURCHASE_SELECT} WHERE id = :id"), {"id": key}).first()
        return _purchase_from_row(found) if found is not None else None

    def complete_purchase(
        self,
        purchase_id: str,
        *,
        stripe_session_id: str,
        amount_micro_usd: int,
        monthly_allowance: int | None,
        now: datetime,
    ) -> tuple[Purchase, bool]:
        from sqlalchemy import text

        current = self.purchase(purchase_id)
        if current is None:
            raise ValueError("PURCHASE_NOT_FOUND")

        def body(connection: Any, pair: WalletPair) -> tuple[Purchase, bool]:
            found = connection.execute(
                text(f"{_PURCHASE_SELECT} WHERE id = :id FOR UPDATE"), {"id": UUID(purchase_id)}
            ).one()
            row = _purchase_from_row(found)
            _check_completion(row, stripe_session_id, amount_micro_usd)
            if row.status == "paid":
                return row, False
            pair.fund(PAID, row.fibon_atomic, source="stripe")
            connection.execute(
                text(
                    """
                    UPDATE public.customer_fibon_purchases
                    SET status = 'paid', stripe_session_id = :session_id, paid_at_utc = :now
                    WHERE id = :id
                    """
                ),
                {"session_id": stripe_session_id, "now": now, "id": UUID(purchase_id)},
            )
            return replace(row, status="paid", stripe_session_id=stripe_session_id), True

        return self._with_pair(current.workspace_id, monthly_allowance, now, body)

    def fail_purchase(self, purchase_id: str) -> Purchase | None:
        from sqlalchemy import text

        with sync_transaction() as connection:
            connection.execute(
                text(
                    "UPDATE public.customer_fibon_purchases SET status = 'failed' "
                    "WHERE id = :id AND status = 'pending'"
                ),
                {"id": UUID(purchase_id)},
            )
        return self.purchase(purchase_id)


_RESERVATION_SELECT = """
SELECT task_id, workspace_id, difficulty_grade, charge_atomic, worker_reward_atomic, treasury_atomic,
       free_atomic, paid_atomic, free_period_month, status, created_at_utc, settled_at_utc
FROM public.customer_fibon_reservations
"""

_PURCHASE_SELECT = """
SELECT id, workspace_id, principal_id, amount_micro_usd, price_micro_usd_per_fibon, fibon_atomic,
       status, idempotency_key, stripe_session_id, checkout_url
FROM public.customer_fibon_purchases
"""


def _reservation_from_row(row: Any) -> Reservation:
    return Reservation(
        str(row.task_id),
        row.workspace_id,
        int(row.difficulty_grade),
        int(row.charge_atomic),
        int(row.worker_reward_atomic),
        int(row.treasury_atomic),
        int(row.free_atomic),
        int(row.paid_atomic),
        str(row.free_period_month) if row.free_period_month is not None else None,
        str(row.status),
        row.created_at_utc,
        row.settled_at_utc,
    )


def _purchase_from_row(row: Any) -> Purchase:
    return Purchase(
        str(row.id),
        row.workspace_id,
        row.principal_id,
        int(row.amount_micro_usd),
        int(row.price_micro_usd_per_fibon),
        int(row.fibon_atomic),
        str(row.status),
        str(row.idempotency_key),
        str(row.stripe_session_id) if row.stripe_session_id is not None else None,
        str(row.checkout_url) if row.checkout_url is not None else None,
    )


memory_store = MemoryFibonStore()
_sql_store = SqlFibonStore()


def fibon_store() -> FibonStore:
    return _sql_store if sync_database_configured() else memory_store
