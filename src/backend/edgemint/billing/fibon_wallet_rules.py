"""Pure FIBON wallet rules shared by the in-memory and Postgres stores.

A workspace has a 'free_monthly' and a 'paid' wallet. Tasks draw the free wallet first.
When the month changes, the unused free balance expires and the monthly allowance is funded.
Every movement is a double-entry posting with one positive integer amount.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

FREE_MONTHLY = "free_monthly"
PAID = "paid"
WALLET_KINDS = (FREE_MONTHLY, PAID)
WALLET_IDS = {FREE_MONTHLY: "wal_free_monthly", PAID: "wal_paid"}
WALLET_NAMES = {FREE_MONTHLY: "Monthly free", PAID: "Paid"}
RELEASE_STATUSES = frozenset({"failed", "cancelled", "expired"})


def whole(name: str, value: object) -> int:
    if type(value) is not int:
        raise ValueError(f"{name}_MUST_BE_INT")
    return value


def month_of(now: datetime) -> str:
    return now.astimezone(UTC).strftime("%Y-%m")


@dataclass
class WalletState:
    kind: str
    available: int = 0
    reserved: int = 0
    spent: int = 0
    expired: int = 0
    funded: int = 0
    period_month: str | None = None


@dataclass(frozen=True, slots=True)
class Posting:
    entry_kind: str
    debit: str
    credit: str
    amount: int
    task_id: str | None = None
    source: str | None = None


@dataclass
class WalletPair:
    free: WalletState
    paid: WalletState
    postings: list[Posting] = field(default_factory=list)

    def wallet(self, kind: str) -> WalletState:
        if kind == FREE_MONTHLY:
            return self.free
        if kind == PAID:
            return self.paid
        raise ValueError("BILLING_WALLET_MISSING")

    def available_total(self) -> int:
        return self.free.available + self.paid.available

    def reserved_total(self) -> int:
        return self.free.reserved + self.paid.reserved

    def roll_month(self, month: str, monthly_allowance: int) -> None:
        allowance = whole("monthlyAllowance", monthly_allowance)
        if allowance < 0:
            raise ValueError("NEGATIVE_INPUT")
        if self.free.period_month == month:
            return
        if self.free.available > 0:
            amount = self.free.available
            self.free.available = 0
            self.free.expired += amount
            self._post("expire", f"wallet:{FREE_MONTHLY}:available", f"expiry:{FREE_MONTHLY}", amount)
        self.free.period_month = month
        if allowance > 0:
            self.fund(FREE_MONTHLY, allowance, source="monthly-allowance")

    def fund(self, kind: str, amount: int, *, source: str) -> None:
        value = whole("amount", amount)
        if value <= 0:
            raise ValueError("BILLING_AMOUNT_INVALID")
        wallet = self.wallet(kind)
        wallet.available += value
        wallet.funded += value
        self._post("fund", f"funding:{source}", f"wallet:{kind}:available", value, source=source)

    def reserve(self, task_id: str, charge_atomic: int) -> tuple[int, int]:
        charge = whole("charge", charge_atomic)
        if charge < 0:
            raise ValueError("NEGATIVE_INPUT")
        if self.available_total() < charge:
            raise ValueError("INSUFFICIENT_FIBONAI")
        free_take = min(self.free.available, charge)
        paid_take = charge - free_take
        for kind, amount in ((FREE_MONTHLY, free_take), (PAID, paid_take)):
            if amount == 0:
                continue
            wallet = self.wallet(kind)
            wallet.available -= amount
            wallet.reserved += amount
            self._post(
                "reserve", f"wallet:{kind}:available", f"wallet:{kind}:reserved", amount, task_id=task_id
            )
        return free_take, paid_take

    def spend(self, task_id: str, free_take: int, paid_take: int) -> None:
        for kind, amount in ((FREE_MONTHLY, free_take), (PAID, paid_take)):
            if amount == 0:
                continue
            wallet = self.wallet(kind)
            if wallet.reserved < amount:
                raise ValueError("BILLING_INVARIANT")
            wallet.reserved -= amount
            wallet.spent += amount
            self._post("spend", f"wallet:{kind}:reserved", "usage:recognized", amount, task_id=task_id)

    def release(self, task_id: str, free_take: int, paid_take: int, free_period: str | None) -> None:
        """Return a hold. Free FIBON held from an earlier month expires instead of coming back."""
        for kind, amount in ((FREE_MONTHLY, free_take), (PAID, paid_take)):
            if amount == 0:
                continue
            wallet = self.wallet(kind)
            if wallet.reserved < amount:
                raise ValueError("BILLING_INVARIANT")
            wallet.reserved -= amount
            wallet.available += amount
            self._post(
                "release", f"wallet:{kind}:reserved", f"wallet:{kind}:available", amount, task_id=task_id
            )
        if free_take and free_period is not None and free_period != self.free.period_month:
            self.free.available -= free_take
            self.free.expired += free_take
            self._post(
                "expire",
                f"wallet:{FREE_MONTHLY}:available",
                f"expiry:{FREE_MONTHLY}",
                free_take,
                task_id=task_id,
            )

    def check(self) -> None:
        for wallet in (self.free, self.paid):
            numbers = (wallet.available, wallet.reserved, wallet.spent, wallet.expired, wallet.funded)
            if any(type(number) is not int or number < 0 for number in numbers):
                raise ValueError("BILLING_INVARIANT")
            if wallet.available + wallet.reserved + wallet.spent + wallet.expired != wallet.funded:
                raise ValueError("BILLING_INVARIANT")
        for posting in self.postings:
            if type(posting.amount) is not int or posting.amount <= 0 or posting.debit == posting.credit:
                raise ValueError("BILLING_INVARIANT")

    def _post(
        self,
        entry_kind: str,
        debit: str,
        credit: str,
        amount: int,
        *,
        task_id: str | None = None,
        source: str | None = None,
    ) -> None:
        if type(amount) is not int or amount <= 0 or debit == credit:
            raise ValueError("BILLING_AMOUNT_INVALID")
        self.postings.append(Posting(entry_kind, debit, credit, amount, task_id, source))


def wallet_row(wallet: WalletState) -> dict[str, object]:
    return {
        "id": WALLET_IDS[wallet.kind],
        "name": WALLET_NAMES[wallet.kind],
        "kind": wallet.kind,
        "availableFibonAtomic": wallet.available,
        "reservedFibonAtomic": wallet.reserved,
        "periodMonth": wallet.period_month if wallet.kind == FREE_MONTHLY else None,
        "expires": wallet.kind == FREE_MONTHLY,
        "builtin": True,
    }
