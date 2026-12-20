"""Structured consensus test log: Python logging plus a Postgres table (migration 055).

Every call writes a Python log line and queues a row for ``public.consensus_events``. The
row is written by a small background thread, so a slow or unavailable database never blocks
or fails the consensus path. Nothing here raises. A write that cannot be stored is counted
(``log_events_failed_writes`` / ``log_events_dropped``) and its content is already in the
Python log line.

Rows carry metadata only: scores, statuses, hashes, lengths and counts. Prompts, response
text, credentials and tokens are removed by ``sanitize_attributes``; the text itself stays in
``consensus_responses`` and is joined by ``session_id``.
"""

from __future__ import annotations

import json
import logging
import queue
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text

from edgemint.consensus.metrics import metrics

_log = logging.getLogger("edgemint.consensus.events")

LEVELS = ("debug", "info", "warn", "error", "fatal")
COMPONENTS = (
    "engine",
    "similarity",
    "rules",
    "validation",
    "bridge",
    "registry",
    "upload",
    "recovery",
    "runner",
    "queue",
)
OUTCOMES = ("success", "failure", "none")
RETENTION = timedelta(days=30)

_PY_LEVEL = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warn": logging.WARNING,
    "error": logging.ERROR,
    "fatal": logging.CRITICAL,
}
_MAX_MESSAGE = 2000
_MAX_STRING = 500
_MAX_ATTRIBUTES_BYTES = 15_000
_MAX_LIST = 40
_MAX_DEPTH = 4
_QUEUE_LIMIT = 5000
_MEMORY_LIMIT = 2000
_BATCH_ROWS = 100
# Never stored, whatever the caller passes.
_FORBIDDEN_KEYS = frozenset(
    {
        "text",
        "prompt",
        "response",
        "response_text",
        "input_text",
        "instructions",
        "token",
        "access_token",
        "authorization",
        "password",
        "secret",
        "capability",
        "api_key",
        "structured_json",
    }
)


@dataclass(frozen=True)
class LogEvent:
    level: str
    component: str
    event_code: str
    message: str
    outcome: str = "none"
    session_id: str | None = None
    task_id: str | None = None
    assignment_id: str | None = None
    slot: str | None = None
    device_public_id: str | None = None
    run_id: str | None = None
    error_code: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    occurred_at: datetime = field(default_factory=lambda: datetime.now(tz=UTC))

    def as_dict(self) -> dict[str, Any]:
        return {
            "occurredAt": self.occurred_at.isoformat(),
            "level": self.level,
            "component": self.component,
            "eventCode": self.event_code,
            "outcome": self.outcome,
            "sessionId": self.session_id,
            "taskId": self.task_id,
            "assignmentId": self.assignment_id,
            "slot": self.slot,
            "deviceId": self.device_public_id,
            "runId": self.run_id,
            "errorCode": self.error_code,
            "message": self.message,
            "attributes": self.attributes,
        }


def sanitize_attributes(value: Any, *, _depth: int = 0) -> Any:
    """JSON-safe copy without forbidden keys, with bounded strings, lists and depth."""
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        return value if len(value) <= _MAX_STRING else value[:_MAX_STRING] + "..."
    if _depth >= _MAX_DEPTH:
        return "<depth-limit>"
    if isinstance(value, dict):
        return {
            str(key)[:64]: sanitize_attributes(item, _depth=_depth + 1)
            for key, item in value.items()
            if str(key).lower() not in _FORBIDDEN_KEYS
        }
    if isinstance(value, list | tuple | set | frozenset):
        items = list(value)
        cleaned = [sanitize_attributes(item, _depth=_depth + 1) for item in items[:_MAX_LIST]]
        if len(items) > _MAX_LIST:
            cleaned.append(f"<{len(items) - _MAX_LIST} more>")
        return cleaned
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)[:_MAX_STRING]


def _bounded_attributes(attributes: dict[str, Any]) -> dict[str, Any]:
    cleaned = sanitize_attributes(attributes)
    if not isinstance(cleaned, dict):
        return {}
    encoded = json.dumps(cleaned, ensure_ascii=False, default=str)
    if len(encoded.encode("utf-8")) <= _MAX_ATTRIBUTES_BYTES:
        return cleaned
    return {"truncated": True, "keys": sorted(cleaned)[:50]}


class _EventSink:
    """Bounded in-memory ring plus a background Postgres writer."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._memory: deque[LogEvent] = deque(maxlen=_MEMORY_LIMIT)
        self._queue: queue.Queue[LogEvent] = queue.Queue(maxsize=_QUEUE_LIMIT)
        self._thread: threading.Thread | None = None
        self._database_override: bool | None = None
        self._pending = 0
        self._idle = threading.Condition(self._lock)

    # -- configuration ------------------------------------------------------------------

    def database_enabled(self) -> bool:
        if self._database_override is not None:
            return self._database_override
        from edgemint.building_blocks.sync_database import sync_database_configured

        try:
            return sync_database_configured()
        except Exception:
            return False

    def set_database_enabled(self, value: bool | None) -> None:
        """Tests force the sink off (or on); None restores the settings-based default."""
        self._database_override = value

    # -- write path ---------------------------------------------------------------------

    def emit(self, event: LogEvent) -> None:
        with self._lock:
            self._memory.append(event)
        if not self.database_enabled():
            return
        try:
            with self._lock:
                self._queue.put_nowait(event)
                self._pending += 1
        except queue.Full:
            metrics.increment("log_events_dropped")
            _log.error("consensus log queue full, event %s not stored in the database", event.event_code)
            return
        self._ensure_thread()

    def _ensure_thread(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._run, name="consensus-event-writer", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while True:
            try:
                first = self._queue.get(timeout=5)
            except queue.Empty:
                with self._lock:
                    if self._queue.empty():
                        self._thread = None
                        return
                continue
            batch = [first]
            while len(batch) < _BATCH_ROWS:
                try:
                    batch.append(self._queue.get_nowait())
                except queue.Empty:
                    break
            try:
                insert_events(batch)
            except Exception:
                metrics.increment("log_events_failed_writes", len(batch))
                _log.exception(
                    "consensus log database write failed for %d events (first: %s)",
                    len(batch),
                    batch[0].event_code,
                )
            finally:
                with self._idle:
                    self._pending -= len(batch)
                    self._idle.notify_all()

    def flush(self, timeout: float = 10.0) -> bool:
        """Wait until queued rows were written (or failed). Returns False on timeout."""
        with self._idle:
            return self._idle.wait_for(lambda: self._pending <= 0, timeout=timeout)

    # -- in-memory view -----------------------------------------------------------------

    def recent(self) -> list[LogEvent]:
        with self._lock:
            return list(self._memory)

    def clear(self) -> None:
        with self._lock:
            self._memory.clear()


_sink = _EventSink()
_throttle_lock = threading.Lock()
_throttle_last: dict[tuple[str, str | None, str | None, str | None], float] = {}
_throttle_suppressed: dict[tuple[str, str | None, str | None, str | None], int] = {}
_THROTTLE_KEYS_MAX = 2000


def _throttled(key: tuple[str, str | None, str | None, str | None], seconds: float) -> int | None:
    """None when the event may be emitted; otherwise it is suppressed. Returns the suppressed count to attach."""
    now = time.monotonic()
    with _throttle_lock:
        last = _throttle_last.get(key)
        if last is not None and now - last < seconds:
            _throttle_suppressed[key] = _throttle_suppressed.get(key, 0) + 1
            return None
        if len(_throttle_last) >= _THROTTLE_KEYS_MAX:
            _throttle_last.clear()
            _throttle_suppressed.clear()
        _throttle_last[key] = now
        return _throttle_suppressed.pop(key, 0)

_INSERT = text(
    """
    INSERT INTO public.consensus_events (
      occurred_at, level, component, event_code, outcome, session_id, task_id,
      assignment_id, slot, device_public_id, run_id, error_code, message, attributes_json
    ) VALUES (
      :occurred_at, :level, :component, :event_code, :outcome, :session_id, :task_id,
      :assignment_id, :slot, :device_public_id, :run_id, :error_code, :message,
      CAST(:attributes AS jsonb)
    )
    """
)


def insert_events(events: list[LogEvent]) -> None:
    from edgemint.building_blocks.sync_database import sync_transaction

    rows = [
        {
            "occurred_at": event.occurred_at,
            "level": event.level,
            "component": event.component,
            "event_code": event.event_code,
            "outcome": event.outcome,
            "session_id": event.session_id,
            "task_id": event.task_id,
            "assignment_id": event.assignment_id,
            "slot": event.slot,
            "device_public_id": event.device_public_id,
            "run_id": event.run_id,
            "error_code": event.error_code,
            "message": event.message,
            "attributes": json.dumps(event.attributes, ensure_ascii=False, default=str),
        }
        for event in events
    ]
    with sync_transaction() as connection:
        connection.execute(_INSERT, rows)


def log_event(
    level: str,
    component: str,
    event_code: str,
    message: str = "",
    *,
    outcome: str = "none",
    session_id: str | None = None,
    task_id: str | None = None,
    assignment_id: str | None = None,
    slot: str | None = None,
    device_public_id: str | None = None,
    run_id: str | None = None,
    error_code: str | None = None,
    exc: BaseException | None = None,
    throttle_seconds: float | None = None,
    **attributes: Any,
) -> None:
    """Record one consensus event. Never raises.

    ``throttle_seconds`` limits a repeating condition (for example a phone polling without a
    session) to one event per interval per code/device/task/session; the next emitted event
    carries ``suppressedSinceLast``.
    """
    try:
        if throttle_seconds is not None:
            suppressed = _throttled((event_code, device_public_id, task_id, session_id), throttle_seconds)
            if suppressed is None:
                return
            if suppressed:
                attributes["suppressedSinceLast"] = suppressed
        if level not in LEVELS:
            level = "warn"
        if component not in COMPONENTS:
            component = "engine"
        if outcome not in OUTCOMES:
            outcome = "none"
        if slot not in {None, "A", "B", "C"}:
            attributes["rawSlot"] = str(slot)[:16]
            slot = None
        if exc is not None:
            attributes["exceptionType"] = type(exc).__name__
            attributes["exception"] = str(exc)[:_MAX_STRING]
        bounded = _bounded_attributes(attributes)
        event = LogEvent(
            level=level,
            component=component,
            event_code=event_code[:96],
            message=(message or event_code)[:_MAX_MESSAGE],
            outcome=outcome,
            session_id=session_id,
            task_id=task_id,
            assignment_id=assignment_id,
            slot=slot,
            device_public_id=device_public_id,
            run_id=run_id,
            error_code=error_code[:96] if error_code else None,
            attributes=bounded,
        )
        _log.log(
            _PY_LEVEL[level],
            "consensus %s %s %s session=%s task=%s assignment=%s slot=%s device=%s run=%s err=%s attrs=%s",
            component,
            event_code,
            event.message,
            session_id,
            task_id,
            assignment_id,
            slot,
            device_public_id,
            run_id,
            event.error_code,
            json.dumps(bounded, ensure_ascii=False, default=str, sort_keys=True),
            exc_info=exc if exc is not None and level in {"error", "fatal"} else None,
        )
        _sink.emit(event)
    except Exception:  # pragma: no cover - last-resort guard, logging must never break callers
        try:
            _log.exception("consensus log_event failed for %s", event_code)
        except Exception:
            return


def recent_events() -> list[LogEvent]:
    return _sink.recent()


def clear_recent_events() -> None:
    _sink.clear()


def flush(timeout: float = 10.0) -> bool:
    return _sink.flush(timeout)


def set_database_enabled(value: bool | None) -> None:
    _sink.set_database_enabled(value)


def purge_cutoff(now: datetime | None = None) -> datetime:
    return (now or datetime.now(tz=UTC)) - RETENTION
