"""Worker app diagnostic events: batch ingestion from phones, retention and operator queries.

Events are metadata only. The phone already filters attributes through an allowlist; the server
applies its own allowlist and redaction so a buggy or old client cannot store task content,
prompts, model output, credentials or emails.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

MAX_EVENTS_PER_BATCH = 200
RETENTION = timedelta(days=30)
PURGE_BATCH_ROWS = 5_000
MAX_MESSAGE_CHARS = 2_000
MAX_STACK_CHARS = 16_000
MAX_ATTRIBUTE_VALUE_CHARS = 256
MAX_ATTRIBUTES = 40

EventLevel = Literal["debug", "info", "warn", "error", "fatal"]
EventOutcome = Literal["success", "failure", "none"]

ALLOWED_ATTRIBUTE_KEYS = frozenset(
    {
        "artifactName",
        "attempt",
        "backend",
        "bytesDone",
        "bytesTotal",
        "batteryPercent",
        "charging",
        "contentLength",
        "droppedEvents",
        "expectedBytes",
        "actualBytes",
        "hashPrefix",
        "httpMethod",
        "httpPath",
        "httpStatus",
        "inputChars",
        "modelId",
        "modelVersion",
        "network",
        "outputChars",
        "outputHash",
        "percent",
        "promptHash",
        "ramMb",
        "freeStorageBytes",
        "reason",
        "resumeOffset",
        "retryable",
        "runtime",
        "stage",
        "thermalState",
        "tokensIn",
        "tokensOut",
        "fromState",
        "toState",
        "osVersion",
        "deviceModel",
    }
)

_SECRET_PATTERNS = (
    re.compile(r"(?i)bearer\s+[a-z0-9._~+/=-]{8,}"),
    re.compile(r"\beyJ[a-zA-Z0-9_-]{8,}\.[a-zA-Z0-9_-]{8,}\.[a-zA-Z0-9_-]{8,}\b"),
    re.compile(r"(?i)\b(access|refresh|session|lease|fence)[_-]?token[\"'=: ]+[^\s,\"'}]{6,}"),
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
)


class WorkerAppEvent(BaseModel):
    model_config = ConfigDict(extra="ignore")

    clientEventId: str = Field(min_length=8, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$")
    sequence: int = Field(ge=0)
    occurredAt: datetime
    level: EventLevel
    phase: str = Field(min_length=1, max_length=32)
    message: str = Field(max_length=8_000)
    eventCode: str | None = Field(default=None, max_length=96)
    outcome: EventOutcome = "none"
    errorType: str | None = Field(default=None, max_length=128)
    errorCode: str | None = Field(default=None, max_length=96)
    stackTrace: str | None = Field(default=None, max_length=64_000)
    assignmentId: str | None = Field(default=None, max_length=64)
    taskType: str | None = Field(default=None, max_length=64)
    durationMs: int | None = Field(default=None, ge=0)
    attributes: dict[str, Any] = Field(default_factory=dict)


class WorkerAppEventBatch(BaseModel):
    model_config = ConfigDict(extra="ignore")

    appVersion: str | None = Field(default=None, max_length=32)
    events: list[WorkerAppEvent] = Field(min_length=1, max_length=MAX_EVENTS_PER_BATCH)


def redact_text(value: str) -> str:
    for pattern in _SECRET_PATTERNS:
        value = pattern.sub("[redacted]", value)
    return value


def _truncate(value: str | None, limit: int) -> str | None:
    if value is None:
        return None
    value = redact_text(value)
    return value if len(value) <= limit else value[: limit - 1] + "…"


def sanitize_attributes(raw: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for key, value in raw.items():
        if key not in ALLOWED_ATTRIBUTE_KEYS or len(clean) >= MAX_ATTRIBUTES:
            continue
        if isinstance(value, bool) or value is None:
            clean[key] = value
        elif isinstance(value, int | float):
            clean[key] = value
        elif isinstance(value, str):
            clean[key] = _truncate(value, MAX_ATTRIBUTE_VALUE_CHARS)
    return clean


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def align_client_event_times(
    occurred_at: list[datetime],
    *,
    server_now: datetime,
) -> list[datetime]:
    """Shift a fast device clock onto server UTC. A delayed batch is left as sent."""
    if not occurred_at:
        return []
    normalized = [_as_utc(item) for item in occurred_at]
    server_now = _as_utc(server_now)
    latest = max(normalized)
    if latest <= server_now:
        return normalized
    skew = latest - server_now
    return [item - skew for item in normalized]


def _event_row(
    device_id: UUID,
    app_version: str | None,
    event: WorkerAppEvent,
    *,
    occurred_at: datetime | None = None,
) -> dict[str, Any]:
    occurred = occurred_at or (
        event.occurredAt if event.occurredAt.tzinfo else event.occurredAt.replace(tzinfo=UTC)
    )
    return {
        "worker_device_id": device_id,
        "client_event_id": event.clientEventId,
        "client_sequence": event.sequence,
        "app_version": app_version,
        "event_at_utc": occurred,
        "level": event.level,
        "phase": event.phase.upper()[:32],
        "event_code": event.eventCode,
        "outcome": event.outcome,
        "message": _truncate(event.message, MAX_MESSAGE_CHARS) or "",
        "error_type": _truncate(event.errorType, 128),
        "error_code": event.errorCode,
        "stack_trace": _truncate(event.stackTrace, MAX_STACK_CHARS),
        "assignment_id": event.assignmentId,
        "task_type": event.taskType,
        "duration_ms": event.durationMs,
        "attributes_json": json.dumps(sanitize_attributes(event.attributes)),
    }


_INSERT_SQL = text(
    """
    INSERT INTO public.worker_app_events (
      worker_device_id, client_event_id, client_sequence, app_version, event_at_utc,
      level, phase, event_code, outcome, message, error_type, error_code, stack_trace,
      assignment_id, task_type, duration_ms, attributes_json
    )
    VALUES (
      :worker_device_id, :client_event_id, :client_sequence, :app_version, :event_at_utc,
      :level, :phase, :event_code, :outcome, :message, :error_type, :error_code, :stack_trace,
      :assignment_id, :task_type, :duration_ms, CAST(:attributes_json AS jsonb)
    )
    ON CONFLICT (worker_device_id, client_event_id) DO NOTHING
    """
)


async def ingest_worker_app_events(
    connection: AsyncConnection,
    *,
    device_id: UUID,
    batch: WorkerAppEventBatch,
) -> dict[str, int]:
    accepted = 0
    server_now = datetime.now(UTC)
    aligned = align_client_event_times(
        [event.occurredAt for event in batch.events],
        server_now=server_now,
    )
    for event, occurred_at in zip(batch.events, aligned, strict=True):
        result = await connection.execute(
            _INSERT_SQL,
            _event_row(device_id, batch.appVersion, event, occurred_at=occurred_at),
        )
        accepted += int(result.rowcount or 0)
    return {"received": len(batch.events), "accepted": accepted, "duplicates": len(batch.events) - accepted}


async def purge_expired_worker_app_events(
    connection: AsyncConnection,
    *,
    now: datetime | None = None,
    batch_rows: int = PURGE_BATCH_ROWS,
) -> int:
    cutoff = (now or datetime.now(UTC)) - RETENTION
    result = await connection.execute(
        text(
            """
            DELETE FROM public.worker_app_events
            WHERE id IN (
              SELECT id FROM public.worker_app_events
              WHERE event_at_utc < :cutoff
              ORDER BY event_at_utc
              LIMIT :limit
            )
            """
        ),
        {"cutoff": cutoff, "limit": batch_rows},
    )
    return int(result.rowcount or 0)


class WorkerAppEventQuery(BaseModel):
    deviceId: str | None = None
    level: EventLevel | None = None
    phase: str | None = None
    eventCode: str | None = None
    errorCode: str | None = None
    assignmentId: str | None = None
    appVersion: str | None = None
    since: datetime | None = None
    until: datetime | None = None
    beforeId: UUID | None = None
    limit: int = Field(default=100, ge=1, le=500)


def _query_filters(query: WorkerAppEventQuery) -> tuple[list[str], dict[str, Any]]:
    clauses: list[str] = []
    params: dict[str, Any] = {}
    if query.deviceId:
        clauses.append("d.public_id = :device_public_id")
        params["device_public_id"] = query.deviceId
    if query.level:
        clauses.append("e.level = :level")
        params["level"] = query.level
    if query.phase:
        clauses.append("e.phase = :phase")
        params["phase"] = query.phase.upper()
    if query.eventCode:
        clauses.append("e.event_code LIKE :event_code")
        params["event_code"] = query.eventCode.replace("%", "").replace("*", "%") + (
            "" if "*" in query.eventCode else "%"
        )
    if query.errorCode:
        clauses.append("e.error_code = :error_code")
        params["error_code"] = query.errorCode
    if query.assignmentId:
        clauses.append("e.assignment_id = :assignment_id")
        params["assignment_id"] = query.assignmentId
    if query.appVersion:
        clauses.append("e.app_version = :app_version")
        params["app_version"] = query.appVersion
    if query.since:
        clauses.append("e.event_at_utc >= :since")
        params["since"] = query.since
    if query.until:
        clauses.append("e.event_at_utc <= :until")
        params["until"] = query.until
    return clauses, params


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


async def list_worker_app_events(
    connection: AsyncConnection, query: WorkerAppEventQuery
) -> dict[str, Any]:
    clauses, params = _query_filters(query)
    if query.beforeId:
        clauses.append(
            "(e.event_at_utc, e.id) < (SELECT event_at_utc, id FROM public.worker_app_events "
            "WHERE id = :before_id)"
        )
        params["before_id"] = query.beforeId
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params["limit"] = query.limit + 1
    rows = (
        await connection.execute(
            text(
                f"""
                SELECT e.id, d.public_id AS device_public_id, e.app_version, e.event_at_utc,
                       e.received_at_utc, e.level, e.phase, e.event_code, e.outcome, e.message,
                       e.error_type, e.error_code, e.stack_trace, e.assignment_id, e.task_type,
                       e.duration_ms, e.attributes_json, e.client_sequence
                FROM public.worker_app_events e
                JOIN public.worker_devices d ON d.id = e.worker_device_id
                {where}
                ORDER BY e.event_at_utc DESC, e.id DESC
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
            "deviceId": row["device_public_id"],
            "appVersion": row["app_version"],
            "occurredAt": _iso(row["event_at_utc"]),
            "receivedAt": _iso(row["received_at_utc"]),
            "level": row["level"],
            "phase": row["phase"],
            "eventCode": row["event_code"],
            "outcome": row["outcome"],
            "message": row["message"],
            "errorType": row["error_type"],
            "errorCode": row["error_code"],
            "stackTrace": row["stack_trace"],
            "assignmentId": row["assignment_id"],
            "taskType": row["task_type"],
            "durationMs": row["duration_ms"],
            "attributes": row["attributes_json"] or {},
            "sequence": row["client_sequence"],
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


MODEL_FUNNEL_STEPS = (
    ("downloadStarted", "model.download.started"),
    ("downloadCompleted", "model.download.completed"),
    ("verifyPassed", "model.verify.passed"),
    ("activateSucceeded", "model.activate.succeeded"),
    ("ready", "model.ready"),
)


async def summarize_worker_app_events(
    connection: AsyncConnection,
    *,
    window: timedelta,
    phase: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    since = (now or datetime.now(UTC)) - window
    params: dict[str, Any] = {"since": since}
    phase_clause = ""
    if phase:
        phase_clause = "AND e.phase = :phase"
        params["phase"] = phase.upper()
    groups = (
        await connection.execute(
            text(
                f"""
                SELECT e.phase,
                       COALESCE(e.error_code, e.event_code, e.error_type, 'unclassified') AS code,
                       COUNT(*) AS occurrences,
                       COUNT(DISTINCT e.worker_device_id) AS devices,
                       MIN(e.event_at_utc) AS first_seen,
                       MAX(e.event_at_utc) AS last_seen,
                       ARRAY_AGG(DISTINCT e.app_version) FILTER (WHERE e.app_version IS NOT NULL)
                         AS app_versions,
                       (ARRAY_AGG(e.message ORDER BY e.event_at_utc DESC))[1] AS sample_message,
                       (ARRAY_AGG(e.id ORDER BY e.event_at_utc DESC))[1] AS sample_event_id
                FROM public.worker_app_events e
                WHERE e.event_at_utc >= :since
                  AND (e.level IN ('error', 'fatal') OR e.outcome = 'failure')
                  {phase_clause}
                GROUP BY 1, 2
                ORDER BY occurrences DESC, last_seen DESC
                LIMIT 100
                """  # noqa: S608 - phase_clause is a fixed string; values are bound parameters
            ),
            params,
        )
    ).mappings().all()
    totals = (
        await connection.execute(
            text(
                """
                SELECT e.level, COUNT(*) AS n
                FROM public.worker_app_events e
                WHERE e.event_at_utc >= :since
                GROUP BY e.level
                """
            ),
            {"since": since},
        )
    ).mappings().all()
    funnel_rows = (
        await connection.execute(
            text(
                """
                SELECT e.event_code, COUNT(DISTINCT e.worker_device_id) AS devices
                FROM public.worker_app_events e
                WHERE e.event_at_utc >= :since AND e.phase = 'MODEL' AND e.event_code IS NOT NULL
                GROUP BY e.event_code
                """
            ),
            {"since": since},
        )
    ).mappings().all()
    funnel_counts = {str(row["event_code"]): int(row["devices"]) for row in funnel_rows}
    model_failures = {
        code: devices
        for code, devices in funnel_counts.items()
        if code.endswith((".failed", ".rejected", ".unsupported"))
    }
    return {
        "since": since.isoformat(),
        "totals": {str(row["level"]): int(row["n"]) for row in totals},
        "groups": [
            {
                "phase": row["phase"],
                "code": row["code"],
                "occurrences": int(row["occurrences"]),
                "devices": int(row["devices"]),
                "firstSeen": _iso(row["first_seen"]),
                "lastSeen": _iso(row["last_seen"]),
                "appVersions": sorted(row["app_versions"] or []),
                "sampleMessage": row["sample_message"],
                "sampleEventId": str(row["sample_event_id"]) if row["sample_event_id"] else None,
            }
            for row in groups
        ],
        "modelFunnel": {
            "steps": [
                {"step": step, "eventCode": code, "devices": funnel_counts.get(code, 0)}
                for step, code in MODEL_FUNNEL_STEPS
            ],
            "failures": dict(sorted(model_failures.items(), key=lambda item: -item[1])),
        },
    }
