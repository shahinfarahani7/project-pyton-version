"""PostgreSQL storage for portal chat tasks.

The chat sidebar reads the task document. Keeping it in Postgres means a
recreated api-gateway still lists the same conversations.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text

from edgemint.building_blocks.sync_database import sync_database_configured, sync_transaction

_schema_ready = False

_ENSURE_SCHEMA = """
CREATE TABLE IF NOT EXISTS public.portal_chat_tasks (
  workspace_id uuid NOT NULL,
  task_id varchar(128) NOT NULL,
  document jsonb NOT NULL,
  created_at_utc timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at_utc timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (workspace_id, task_id),
  CONSTRAINT FK_portal_chat_tasks_workspace
    FOREIGN KEY (workspace_id) REFERENCES public.workspaces(id)
)
"""

_ENSURE_INDEX = """
CREATE INDEX IF NOT EXISTS ix_portal_chat_tasks_workspace_created
  ON public.portal_chat_tasks (workspace_id, created_at_utc DESC)
"""


def database_configured() -> bool:
    return sync_database_configured()


def _parse_time(value: object) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            parsed = datetime.now(tz=UTC)
    else:
        parsed = datetime.now(tz=UTC)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def task_document(task: dict[str, Any]) -> dict[str, Any]:
    """A JSON copy of the portal task. File bytes are not part of the chat row."""
    document = dict(task)
    source = document.get("inputSource")
    if isinstance(source, dict):
        source = dict(source)
        source["file_bytes"] = None
        document["inputSource"] = source
    encoded = json.loads(json.dumps(document))
    if not isinstance(encoded, dict):
        raise TypeError("portal chat task must be a JSON object")
    return encoded


def ensure_schema() -> None:
    global _schema_ready
    if _schema_ready or not database_configured():
        return
    with sync_transaction() as connection:
        connection.execute(text(_ENSURE_SCHEMA))
        connection.execute(text(_ENSURE_INDEX))
    _schema_ready = True


def load_all() -> dict[UUID, list[dict[str, Any]]]:
    if not database_configured():
        return {}
    ensure_schema()
    with sync_transaction() as connection:
        rows = connection.execute(
            text(
                """
                SELECT workspace_id, document
                FROM public.portal_chat_tasks
                ORDER BY created_at_utc ASC
                """
            )
        ).all()
    loaded: dict[UUID, list[dict[str, Any]]] = {}
    for row in rows:
        document = row.document
        if isinstance(document, str):
            document = json.loads(document)
        if not isinstance(document, dict) or not document.get("id"):
            continue
        loaded.setdefault(row.workspace_id, []).append(task_document(document))
    return loaded


def save(workspace_id: UUID, task: dict[str, Any]) -> None:
    if not database_configured():
        return
    ensure_schema()
    document = task_document(task)
    task_id = str(document["id"])
    with sync_transaction() as connection:
        connection.execute(
            text(
                """
                INSERT INTO public.portal_chat_tasks (
                  workspace_id, task_id, document, created_at_utc, updated_at_utc
                )
                VALUES (
                  :workspace_id, :task_id, CAST(:document AS jsonb), :created_at, :updated_at
                )
                ON CONFLICT (workspace_id, task_id) DO UPDATE
                SET document = EXCLUDED.document,
                    updated_at_utc = EXCLUDED.updated_at_utc
                """
            ),
            {
                "workspace_id": workspace_id,
                "task_id": task_id,
                "document": json.dumps(document),
                "created_at": _parse_time(document.get("createdAt")),
                "updated_at": _parse_time(document.get("updatedAt")),
            },
        )


def delete_workspace(workspace_id: UUID) -> None:
    if not database_configured():
        return
    ensure_schema()
    with sync_transaction() as connection:
        connection.execute(
            text("DELETE FROM public.portal_chat_tasks WHERE workspace_id = :workspace_id"),
            {"workspace_id": workspace_id},
        )
