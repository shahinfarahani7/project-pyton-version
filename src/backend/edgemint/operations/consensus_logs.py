"""Read side of ``public.consensus_events`` for the operations portal, plus retention purge."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from edgemint.consensus.event_log import RETENTION

EventLevel = Literal["debug", "info", "warn", "error", "fatal"]
PURGE_BATCH_ROWS = 5000

# A run owns its tasks, so a run filter also finds the session and registry events that do not
# carry run_id themselves.
_RUN_CLAUSE = """(
  e.run_id = :run_id
  OR e.task_id IN (SELECT c.task_id FROM public.consensus_experiment_cases c
                   WHERE c.run_id = :run_id AND c.task_id IS NOT NULL)
  OR e.session_id IN (SELECT c.session_id FROM public.consensus_experiment_cases c
                      WHERE c.run_id = :run_id AND c.session_id IS NOT NULL)
)"""


class ConsensusLogQuery(BaseModel):
    level: EventLevel | None = None
    minLevel: EventLevel | None = None
    component: str | None = None
    eventCode: str | None = None
    errorCode: str | None = None
    sessionId: str | None = None
    taskId: str | None = None
    assignmentId: str | None = None
    runId: str | None = None
    since: datetime | None = None
    until: datetime | None = None
    beforeId: UUID | None = None
    limit: int = Field(default=100, ge=1, le=500)


_LEVEL_ORDER = ("debug", "info", "warn", "error", "fatal")


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _filters(query: ConsensusLogQuery) -> tuple[list[str], dict[str, Any]]:
    clauses: list[str] = []
    params: dict[str, Any] = {}
    if query.level:
        clauses.append("e.level = :level")
        params["level"] = query.level
    if query.minLevel:
        clauses.append("e.level = ANY(:levels)")
        params["levels"] = list(_LEVEL_ORDER[_LEVEL_ORDER.index(query.minLevel) :])
    if query.component:
        clauses.append("e.component = :component")
        params["component"] = query.component
    if query.eventCode:
        clauses.append("e.event_code LIKE :event_code")
        params["event_code"] = query.eventCode.replace("%", "").replace("*", "%") + (
            "" if "*" in query.eventCode else "%"
        )
    if query.errorCode:
        clauses.append("e.error_code = :error_code")
        params["error_code"] = query.errorCode
    if query.sessionId:
        clauses.append("e.session_id = :session_id")
        params["session_id"] = query.sessionId
    if query.taskId:
        clauses.append("e.task_id = :task_id")
        params["task_id"] = query.taskId
    if query.assignmentId:
        clauses.append("e.assignment_id = :assignment_id")
        params["assignment_id"] = query.assignmentId
    if query.runId:
        clauses.append(_RUN_CLAUSE)
        params["run_id"] = query.runId
    if query.since:
        clauses.append("e.occurred_at >= :since")
        params["since"] = query.since
    if query.until:
        clauses.append("e.occurred_at <= :until")
        params["until"] = query.until
    return clauses, params


async def list_consensus_events(connection: AsyncConnection, query: ConsensusLogQuery) -> dict[str, Any]:
    clauses, params = _filters(query)
    if query.beforeId:
        clauses.append(
            "(e.occurred_at, e.id) < (SELECT occurred_at, id FROM public.consensus_events "
            "WHERE id = :before_id)"
        )
        params["before_id"] = query.beforeId
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params["limit"] = query.limit + 1
    rows = (
        await connection.execute(
            text(
                f"""
                SELECT e.id, e.occurred_at, e.level, e.component, e.event_code, e.outcome,
                       e.session_id, e.task_id, e.assignment_id, e.slot, e.device_public_id,
                       e.run_id, e.error_code, e.message, e.attributes_json
                FROM public.consensus_events e
                {where}
                ORDER BY e.occurred_at DESC, e.id DESC
                LIMIT :limit
                """  # noqa: S608 - clauses are fixed strings; values are bound parameters
            ),
            params,
        )
    ).mappings().all()
    has_more = len(rows) > query.limit
    items = [
        {
            "id": str(row["id"]),
            "occurredAt": _iso(row["occurred_at"]),
            "level": row["level"],
            "component": row["component"],
            "eventCode": row["event_code"],
            "outcome": row["outcome"],
            "sessionId": row["session_id"],
            "taskId": row["task_id"],
            "assignmentId": row["assignment_id"],
            "slot": row["slot"],
            "deviceId": row["device_public_id"],
            "runId": row["run_id"],
            "errorCode": row["error_code"],
            "message": row["message"],
            "attributes": row["attributes_json"] or {},
        }
        for row in rows[: query.limit]
    ]
    return {
        "items": items,
        "page": {
            "limit": query.limit,
            "hasMore": has_more,
            "nextBeforeId": items[-1]["id"] if has_more and items else None,
        },
    }


async def summarize_consensus_events(
    connection: AsyncConnection,
    *,
    window: timedelta,
    run_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    since = (now or datetime.now(UTC)) - window
    params: dict[str, Any] = {"since": since}
    run_clause = ""
    if run_id:
        run_clause = f"AND {_RUN_CLAUSE}"
        params["run_id"] = run_id
    groups = (
        await connection.execute(
            text(
                f"""
                SELECT e.component, e.event_code, COALESCE(e.error_code, '') AS error_code,
                       COUNT(*) AS occurrences,
                       MIN(e.occurred_at) AS first_seen, MAX(e.occurred_at) AS last_seen,
                       (ARRAY_AGG(e.message ORDER BY e.occurred_at DESC))[1] AS sample_message,
                       (ARRAY_AGG(e.id ORDER BY e.occurred_at DESC))[1] AS sample_event_id
                FROM public.consensus_events e
                WHERE e.occurred_at >= :since
                  AND (e.level IN ('warn', 'error', 'fatal') OR e.outcome = 'failure')
                  {run_clause}
                GROUP BY 1, 2, 3
                ORDER BY occurrences DESC, last_seen DESC
                LIMIT 100
                """  # noqa: S608 - run_clause is a fixed string; values are bound parameters
            ),
            params,
        )
    ).mappings().all()
    totals = (
        await connection.execute(
            text(
                f"""
                SELECT e.level, COUNT(*) AS n
                FROM public.consensus_events e
                WHERE e.occurred_at >= :since {run_clause}
                GROUP BY e.level
                """  # noqa: S608 - run_clause is a fixed string; values are bound parameters
            ),
            params,
        )
    ).mappings().all()
    return {
        "since": since.isoformat(),
        "totals": {str(row["level"]): int(row["n"]) for row in totals},
        "groups": [
            {
                "component": row["component"],
                "code": row["event_code"],
                "errorCode": row["error_code"] or None,
                "occurrences": int(row["occurrences"]),
                "firstSeen": _iso(row["first_seen"]),
                "lastSeen": _iso(row["last_seen"]),
                "sampleMessage": row["sample_message"],
                "sampleEventId": str(row["sample_event_id"]),
            }
            for row in groups
        ],
    }


async def purge_expired_consensus_events(
    connection: AsyncConnection,
    *,
    now: datetime | None = None,
    batch_rows: int = PURGE_BATCH_ROWS,
) -> int:
    cutoff = (now or datetime.now(UTC)) - RETENTION
    result = await connection.execute(
        text(
            """
            DELETE FROM public.consensus_events
            WHERE id IN (
              SELECT id FROM public.consensus_events
              WHERE occurred_at < :cutoff
              ORDER BY occurred_at
              LIMIT :limit
            )
            """
        ),
        {"cutoff": cutoff, "limit": batch_rows},
    )
    return int(result.rowcount or 0)
