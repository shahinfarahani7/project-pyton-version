"""Admin views and grants for FIBON credit (portal workspaces and app accounts)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

_PORTAL_USERS_SQL = text(
    """
    SELECT a.email, a.principal_id, a.workspace_id, w.name AS workspace_name,
      COALESCE(f.available_atomic, 0)::bigint AS free_available,
      f.period_month AS free_period,
      COALESCE(p.available_atomic, 0)::bigint AS paid_available,
      (COALESCE(f.reserved_atomic, 0) + COALESCE(p.reserved_atomic, 0))::bigint AS reserved
    FROM public.dev_local_accounts a
    JOIN public.workspaces w ON w.id = a.workspace_id
    LEFT JOIN public.customer_fibon_wallets f
      ON f.workspace_id = a.workspace_id AND f.kind = 'free_monthly'
    LEFT JOIN public.customer_fibon_wallets p
      ON p.workspace_id = a.workspace_id AND p.kind = 'paid'
    WHERE a.audience = 'portal'
    ORDER BY a.email
    LIMIT :limit
    """
)


async def list_portal_users(connection: AsyncConnection, *, limit: int = 200) -> list[dict[str, Any]]:
    """Portal accounts with their stored wallet balances.

    The free balance is shown as last stored; the monthly reset is applied the next time the
    workspace uses or views its credit.
    """
    rows = await connection.execute(_PORTAL_USERS_SQL, {"limit": limit})
    return [
        {
            "email": str(row.email),
            "principalId": str(row.principal_id),
            "workspaceId": str(row.workspace_id),
            "workspaceName": str(row.workspace_name),
            "freeAvailableAtomic": int(row.free_available),
            "freePeriodMonth": str(row.free_period) if row.free_period is not None else None,
            "paidAvailableAtomic": int(row.paid_available),
            "reservedAtomic": int(row.reserved),
        }
        for row in rows
    ]


async def portal_workspace_exists(connection: AsyncConnection, workspace_id: object) -> bool:
    found = await connection.execute(
        text(
            """
            SELECT 1 FROM public.dev_local_accounts
            WHERE workspace_id = :workspace_id AND audience = 'portal'
            """
        ),
        {"workspace_id": workspace_id},
    )
    return found.first() is not None
