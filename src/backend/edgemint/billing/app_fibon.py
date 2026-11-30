"""FIBON balance of app (worker) accounts.

A phone is linked to the app account it signed in with (``worker_devices.account_principal_id``).
The account balance is the task credits of its linked phones plus admin grants. Task credits stay
per device in ``worker_fibonai_credits``; nothing is copied.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

MAX_REASON_LENGTH = 500

_BALANCE_SQL = text(
    """
    SELECT
      (SELECT COUNT(*) FROM public.worker_devices d WHERE d.account_principal_id = :principal_id)::int
        AS device_count,
      (SELECT COALESCE(SUM(c.points), 0)
         FROM public.worker_fibonai_credits c
         JOIN public.worker_devices d ON d.id = c.worker_device_id
        WHERE d.account_principal_id = :principal_id)::bigint AS task_credits,
      (SELECT COUNT(*)
         FROM public.worker_fibonai_credits c
         JOIN public.worker_devices d ON d.id = c.worker_device_id
        WHERE d.account_principal_id = :principal_id)::int AS tasks_completed,
      (SELECT COALESCE(SUM(g.amount_atomic), 0)
         FROM public.app_fibon_grants g
        WHERE g.account_principal_id = :principal_id)::bigint AS grants
    """
)


async def account_balance(connection: AsyncConnection, principal_id: UUID) -> dict[str, Any]:
    row = (await connection.execute(_BALANCE_SQL, {"principal_id": principal_id})).one()
    task_credits = int(row.task_credits)
    grants = int(row.grants)
    return {
        "linked": True,
        "points": task_credits + grants,
        "taskCreditsAtomic": task_credits,
        "grantsAtomic": grants,
        "tasksCompleted": int(row.tasks_completed),
        "deviceCount": int(row.device_count),
    }


async def account_for_device_id(connection: AsyncConnection, device_id: object) -> UUID | None:
    found = await connection.execute(
        text("SELECT account_principal_id FROM public.worker_devices WHERE id = :device_id"),
        {"device_id": device_id},
    )
    value = found.scalar_one_or_none()
    return value if isinstance(value, UUID) else None


async def link_device(connection: AsyncConnection, *, device_public_id: str, principal_id: UUID) -> bool:
    """Link a phone to an app account. Signing in with another account moves the link."""
    result = await connection.execute(
        text(
            """
            UPDATE public.worker_devices
            SET account_principal_id = :principal_id,
                account_linked_at_utc = CURRENT_TIMESTAMP
            WHERE public_id = :public_id
            """
        ),
        {"principal_id": principal_id, "public_id": device_public_id},
    )
    return bool(result.rowcount)


async def is_app_account(connection: AsyncConnection, principal_id: UUID) -> bool:
    found = await connection.execute(
        text(
            """
            SELECT 1 FROM public.dev_local_accounts
            WHERE principal_id = :principal_id AND audience = 'app'
            """
        ),
        {"principal_id": principal_id},
    )
    return found.first() is not None


async def list_app_accounts(connection: AsyncConnection, *, limit: int = 200) -> list[dict[str, Any]]:
    rows = await connection.execute(
        text(
            """
            SELECT a.principal_id, a.email,
              (SELECT COUNT(*) FROM public.worker_devices d
                WHERE d.account_principal_id = a.principal_id)::int AS device_count,
              (SELECT COALESCE(SUM(c.points), 0)
                 FROM public.worker_fibonai_credits c
                 JOIN public.worker_devices d ON d.id = c.worker_device_id
                WHERE d.account_principal_id = a.principal_id)::bigint AS task_credits,
              (SELECT COALESCE(SUM(g.amount_atomic), 0)
                 FROM public.app_fibon_grants g
                WHERE g.account_principal_id = a.principal_id)::bigint AS grants
            FROM public.dev_local_accounts a
            WHERE a.audience = 'app'
            ORDER BY a.email
            LIMIT :limit
            """
        ),
        {"limit": limit},
    )
    items: list[dict[str, Any]] = []
    for row in rows:
        task_credits = int(row.task_credits)
        grants = int(row.grants)
        items.append(
            {
                "principalId": str(row.principal_id),
                "email": str(row.email),
                "deviceCount": int(row.device_count),
                "taskCreditsAtomic": task_credits,
                "grantsAtomic": grants,
                "balanceAtomic": task_credits + grants,
            }
        )
    return items


async def grant_app_fibon(
    connection: AsyncConnection,
    *,
    principal_id: UUID,
    amount_atomic: int,
    reason: str,
    granted_by: str,
    idempotency_key: str,
) -> tuple[dict[str, Any], bool]:
    """Record one admin grant. Replaying the same Idempotency-Key returns the first grant."""
    if type(amount_atomic) is not int or amount_atomic <= 0:
        raise ValueError("BILLING_AMOUNT_INVALID")
    cleaned = reason.strip() if isinstance(reason, str) else ""
    if not cleaned or len(cleaned) > MAX_REASON_LENGTH:
        raise ValueError("GRANT_REASON_INVALID")
    inserted = (
        await connection.execute(
            text(
                """
                INSERT INTO public.app_fibon_grants (
                  account_principal_id, amount_atomic, reason, granted_by, idempotency_key
                )
                VALUES (:principal_id, :amount, :reason, :granted_by, :key)
                ON CONFLICT (idempotency_key) DO NOTHING
                RETURNING id
                """
            ),
            {
                "principal_id": principal_id,
                "amount": amount_atomic,
                "reason": cleaned,
                "granted_by": granted_by,
                "key": idempotency_key,
            },
        )
    ).first()
    if inserted is not None:
        return {"id": str(inserted.id), "amountAtomic": amount_atomic, "reason": cleaned}, True
    found = (
        await connection.execute(
            text(
                """
                SELECT id, account_principal_id, amount_atomic, reason
                FROM public.app_fibon_grants WHERE idempotency_key = :key
                """
            ),
            {"key": idempotency_key},
        )
    ).one()
    if found.account_principal_id != principal_id or int(found.amount_atomic) != amount_atomic:
        raise ValueError("IDEMPOTENCY_KEY_REUSED")
    return {"id": str(found.id), "amountAtomic": amount_atomic, "reason": str(found.reason)}, False
