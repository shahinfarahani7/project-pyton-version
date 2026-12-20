"""Versioned reference tasks with controlled acceptable answers.

Reference sessions use the normal assignment shape, so workers cannot tell them
apart. They never reserve or charge a customer, and their results produce
separate reputation evidence. Funding and compensation need a separate approved
policy, so the plan for a reference session pays nobody.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from edgemint.consensus.errors import ConsensusError


@dataclass(frozen=True, slots=True)
class ReferenceTask:
    reference_id: str
    version: str
    task_type: str
    input_text: str
    instructions: str | None
    acceptable_answer: str
    structured_answer: str | None = None

    @property
    def payload_sha256(self) -> str:
        body = f"{self.task_type}\n{self.input_text}\n{self.instructions or ''}"
        return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _path(root: Path | None) -> Path:
    # Answers include Persian text, which LANGUAGE-POLICY.md allows under src/shared only.
    repo_root = root or Path(__file__).resolve().parents[4]
    return repo_root / "src" / "shared" / "consensus" / "reference-tasks-v1.yaml"


def load_reference_tasks(root: Path | None = None) -> dict[str, ReferenceTask]:
    document = yaml.safe_load(_path(root).read_text(encoding="utf-8"))
    if not isinstance(document, dict) or not isinstance(document.get("tasks"), list):
        raise ConsensusError("REFERENCE_TASKS_INVALID")
    version = str(document.get("version", ""))
    tasks: dict[str, ReferenceTask] = {}
    for item in document["tasks"]:
        task = ReferenceTask(
            reference_id=str(item["id"]),
            version=version,
            task_type=str(item["taskType"]),
            input_text=str(item["input"]),
            instructions=item.get("instructions"),
            acceptable_answer=str(item["acceptableAnswer"]),
            structured_answer=item.get("structuredAnswer"),
        )
        if task.reference_id in tasks:
            raise ConsensusError("REFERENCE_TASK_DUPLICATE", task.reference_id)
        tasks[task.reference_id] = task
    return tasks


@lru_cache
def cached_reference_tasks() -> dict[str, ReferenceTask]:
    return load_reference_tasks()


def reference_task(reference_id: str) -> ReferenceTask:
    found = cached_reference_tasks().get(reference_id)
    if found is None:
        raise ConsensusError("REFERENCE_TASK_UNKNOWN", reference_id)
    return found
