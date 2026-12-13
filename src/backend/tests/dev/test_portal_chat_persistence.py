"""Portal chats stay available after the in-memory task list is discarded."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest
from edgemint.dev import fixtures, portal_chat_tasks


def _install_store(monkeypatch: pytest.MonkeyPatch) -> dict[UUID, dict[str, dict[str, Any]]]:
    stored: dict[UUID, dict[str, dict[str, Any]]] = {}

    def save(workspace_id: UUID, task: dict[str, Any]) -> None:
        stored.setdefault(workspace_id, {})[str(task["id"])] = json.loads(json.dumps(task))

    def load_all() -> dict[UUID, list[dict[str, Any]]]:
        return {
            workspace_id: [dict(task) for task in tasks.values()]
            for workspace_id, tasks in stored.items()
        }

    def delete_workspace(workspace_id: UUID) -> None:
        stored.pop(workspace_id, None)

    monkeypatch.setattr(portal_chat_tasks, "database_configured", lambda: True)
    monkeypatch.setattr(portal_chat_tasks, "save", save)
    monkeypatch.setattr(portal_chat_tasks, "load_all", load_all)
    monkeypatch.setattr(portal_chat_tasks, "delete_workspace", delete_workspace)
    monkeypatch.setattr(fixtures, "_reconcile_worker_pending_tasks", lambda: [])
    monkeypatch.setattr(fixtures, "_sync_pending_tasks_to_worker_queue", lambda tasks: None)
    monkeypatch.setattr(
        "edgemint.dev.assignment_bridge.enqueue_assignment_for_worker",
        lambda **kwargs: {},
    )
    return stored


def test_chat_is_reloaded_after_the_process_forgets_it(monkeypatch: pytest.MonkeyPatch) -> None:
    stored = _install_store(monkeypatch)
    workspace_id = UUID(int=530)
    fixtures._portal_tasks_hydrated = False
    fixtures.forget_private_workspace(workspace_id)
    fixtures.register_private_workspace(workspace_id)

    created = fixtures.create_dev_task(
        workspace_id,
        task_type="text.direct",
        input_text="hello from before the restart",
    )
    assert fixtures.update_dev_task_execution(
        created["id"],
        lifecycle_status="succeeded",
        execution_status="completed",
        result_text="answer that must remain",
    )

    fixtures._created_tasks.clear()
    fixtures._portal_tasks_hydrated = False
    restored = fixtures.dev_tasks(workspace_id)["items"]
    assert [item["id"] for item in restored] == [created["id"]]
    assert restored[0]["inputText"] == "hello from before the restart"
    assert restored[0]["resultText"] == "answer that must remain"
    assert stored[workspace_id][created["id"]]["lifecycleStatus"] == "succeeded"

    fixtures.forget_private_workspace(workspace_id)
    assert workspace_id not in stored


def test_a_failed_save_does_not_leave_the_chat_in_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_store(monkeypatch)

    def reject(workspace_id: UUID, task: dict[str, Any]) -> None:
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(portal_chat_tasks, "save", reject)
    workspace_id = UUID(int=531)
    fixtures._portal_tasks_hydrated = False
    fixtures.forget_private_workspace(workspace_id)
    fixtures.register_private_workspace(workspace_id)

    with pytest.raises(RuntimeError, match="database unavailable"):
        fixtures.create_dev_task(workspace_id, task_type="text.direct", input_text="do not keep me")

    assert fixtures.dev_tasks(workspace_id)["items"] == []
    fixtures.forget_private_workspace(workspace_id)
