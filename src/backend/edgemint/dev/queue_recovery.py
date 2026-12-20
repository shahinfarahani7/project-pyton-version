"""Decide what to do with a portal task when the worker queue may have been lost.

The worker queue lives in the memory of worker-registry. After a restart of that process, or of
api-gateway, the portal task rows (PostgreSQL) are the source of truth. This module holds the pure
decision so it can be tested without either process.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from typing import Any, Literal

Decision = Literal["requeue", "skip", "input_lost"]

REQUEUE_LIFECYCLES = frozenset({"queued", "running"})
INPUT_LOST_CODE = "INPUT_LOST_ON_RESTART"
INPUT_LOST_REASON = "The uploaded input was not kept across a service restart. Submit the task again."


def decide(task: dict[str, Any], open_task_ids: Collection[str], *, has_task_input: Callable[[str], bool]) -> Decision:
    """requeue: put it back; skip: leave it; input_lost: fail it, its input cannot be rebuilt."""
    task_id = task.get("id")
    if not task_id or not task.get("taskType"):
        return "skip"
    if task.get("executionStatus") != "pending":
        return "skip"
    if task.get("lifecycleStatus") not in REQUEUE_LIFECYCLES:
        return "skip"
    if task.get("consensusSessionId"):
        return "skip"  # consensus slots are rebuilt from the session by recover_pinned_assignments
    if task_id in open_task_ids:
        return "skip"
    if task.get("inputUploadRequired") and not has_task_input(str(task_id)):
        return "input_lost"
    return "requeue"
