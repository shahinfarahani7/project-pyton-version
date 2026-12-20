"""Admin-started 100-task consensus experiment (development and test environments only).

The runner creates the ground-truth tasks of ``consensus_experiment_dataset`` through the same
portal task path a customer uses, keeps a bounded number open at once, watches each session until
it is decided or failed, and builds a report that compares every outcome with the known answer.

Start funds the dedicated workspace with test FIBON (the existing grant path of the in-process
FIBON store; no money moves). Stop ends new task creation and cancels this run's tasks that no
phone has received yet; tasks a phone already holds finish normally.

State lives in ``public.consensus_experiment_runs`` / ``consensus_experiment_cases`` when a
database is configured, so an api-gateway restart resumes the run instead of losing it.
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from edgemint.consensus.event_log import log_event
from edgemint.dev import consensus_experiment_dataset as dataset_module
from edgemint.dev.consensus_experiment_dataset import ExperimentCase, answer_matches

_log = logging.getLogger(__name__)

RUNNING = "running"
STOPPING = "stopping"
STOPPED = "stopped"
COMPLETED = "completed"
FAILED = "failed"
INTERRUPTED = "interrupted"
ACTIVE_STATUSES = frozenset({RUNNING, STOPPING})

CASE_PENDING = "pending"
CASE_CREATED = "created"
CASE_DECIDED = "decided"
CASE_FAILED = "failed"
CASE_CANCELLED = "cancelled"
CASE_TERMINAL = frozenset({CASE_DECIDED, CASE_FAILED, CASE_CANCELLED})

DEFAULT_MAX_OPEN = 6
MAX_OPEN_LIMIT = 50
POLL_SECONDS = 2.0
CONSECUTIVE_CAPACITY_FAILURES_TO_STOP = 3
CONSECUTIVE_CREATE_FAILURES_TO_STOP = 3
CONSECUTIVE_TICK_ERRORS_TO_FAIL = 10
CONSECUTIVE_DISCONNECT_TICKS_TO_STOP = 3
PREVIEW_CHARS = 160
MIN_ELIGIBLE_WORKERS = 3
NO_ELIGIBLE_WORKERS_DETAIL = "No eligible workers connected"

CONSENSUS_OUTCOMES = frozenset({"full_consensus", "majority_consensus"})
_NO_DECISION_FAILED_STATES = frozenset({"execution_failed", "failed", "refund_pending", "refunded"})


class ExperimentError(Exception):
    def __init__(self, code: str, detail: str = "", status: int = 409) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail or code
        self.status = status


@dataclass(frozen=True, slots=True)
class RunRow:
    run_id: str
    status: str
    workspace_id: UUID
    dataset_sha256: str
    total_cases: int
    max_open_tasks: int
    config: dict[str, Any]
    started_by: str | None
    stop_requested: bool
    reason_code: str | None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class CaseRow:
    run_id: str
    case_id: str
    ordinal: int
    category: str
    expected_consensus: str
    status: str = CASE_PENDING
    task_id: str | None = None
    session_id: str | None = None
    outcome: str | None = None
    result: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None
    decided_at: datetime | None = None


def _now() -> datetime:
    return datetime.now(tz=UTC)


# Stores


class ExperimentStore(Protocol):
    def create_run(self, run: RunRow, cases: list[CaseRow]) -> None: ...

    def get_run(self, run_id: str) -> RunRow | None: ...

    def active_run(self) -> RunRow | None: ...

    def latest_run(self) -> RunRow | None: ...

    def list_runs(self, limit: int) -> list[RunRow]: ...

    def update_run(self, run_id: str, **fields: Any) -> RunRow | None: ...

    def cases(self, run_id: str) -> list[CaseRow]: ...

    def update_case(self, run_id: str, case_id: str, **fields: Any) -> None: ...


class MemoryExperimentStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._runs: dict[str, RunRow] = {}
        self._cases: dict[str, dict[str, CaseRow]] = {}

    def create_run(self, run: RunRow, cases: list[CaseRow]) -> None:
        with self._lock:
            if any(item.status in ACTIVE_STATUSES for item in self._runs.values()):
                raise ExperimentError("EXPERIMENT_ALREADY_RUNNING")
            self._runs[run.run_id] = run
            self._cases[run.run_id] = {case.case_id: case for case in cases}

    def get_run(self, run_id: str) -> RunRow | None:
        with self._lock:
            return self._runs.get(run_id)

    def active_run(self) -> RunRow | None:
        with self._lock:
            return next((run for run in self._runs.values() if run.status in ACTIVE_STATUSES), None)

    def latest_run(self) -> RunRow | None:
        with self._lock:
            return max(self._runs.values(), key=lambda run: run.created_at, default=None)

    def list_runs(self, limit: int) -> list[RunRow]:
        with self._lock:
            return sorted(self._runs.values(), key=lambda run: run.created_at, reverse=True)[:limit]

    def update_run(self, run_id: str, **fields: Any) -> RunRow | None:
        with self._lock:
            run = self._runs.get(run_id)
            if run is None:
                return None
            updated = replace(run, updated_at=_now(), **fields)
            self._runs[run_id] = updated
            return updated

    def cases(self, run_id: str) -> list[CaseRow]:
        with self._lock:
            return sorted(self._cases.get(run_id, {}).values(), key=lambda case: case.ordinal)

    def update_case(self, run_id: str, case_id: str, **fields: Any) -> None:
        with self._lock:
            case = self._cases[run_id][case_id]
            self._cases[run_id][case_id] = replace(case, **fields)


_RUN_COLUMNS = (
    "run_id, status, workspace_id, dataset_sha256, total_cases, max_open_tasks, config, started_by, "
    "stop_requested, reason_code, created_at_utc, updated_at_utc, finished_at_utc"
)
_CASE_COLUMNS = (
    "run_id, case_id, ordinal, category, expected_consensus, status, task_id, session_id, outcome, "
    "result, created_at_utc, decided_at_utc"
)
_RUN_FIELDS = {
    "status": "status",
    "stop_requested": "stop_requested",
    "reason_code": "reason_code",
    "finished_at": "finished_at_utc",
    "config": "config",
}
_CASE_FIELDS = {
    "status": "status",
    "task_id": "task_id",
    "session_id": "session_id",
    "outcome": "outcome",
    "result": "result",
    "created_at": "created_at_utc",
    "decided_at": "decided_at_utc",
}


def _json_value(value: Any) -> Any:
    return value if isinstance(value, dict) else json.loads(value)


def _run_from_row(row: Any) -> RunRow:
    return RunRow(
        run_id=row.run_id,
        status=row.status,
        workspace_id=row.workspace_id,
        dataset_sha256=row.dataset_sha256,
        total_cases=row.total_cases,
        max_open_tasks=row.max_open_tasks,
        config=_json_value(row.config),
        started_by=row.started_by,
        stop_requested=row.stop_requested,
        reason_code=row.reason_code,
        created_at=row.created_at_utc,
        updated_at=row.updated_at_utc,
        finished_at=row.finished_at_utc,
    )


def _case_from_row(row: Any) -> CaseRow:
    return CaseRow(
        run_id=row.run_id,
        case_id=row.case_id,
        ordinal=row.ordinal,
        category=row.category,
        expected_consensus=row.expected_consensus,
        status=row.status,
        task_id=row.task_id,
        session_id=row.session_id,
        outcome=row.outcome,
        result=_json_value(row.result),
        created_at=row.created_at_utc,
        decided_at=row.decided_at_utc,
    )


class SqlExperimentStore:
    """Postgres store (``database/sql/055_consensus_events.sql``). Each method is one short transaction."""

    def create_run(self, run: RunRow, cases: list[CaseRow]) -> None:
        from edgemint.building_blocks.sync_database import sync_transaction

        try:
            with sync_transaction() as connection:
                connection.execute(
                    text(
                        """
                        INSERT INTO public.consensus_experiment_runs (
                          run_id, status, workspace_id, dataset_sha256, total_cases, max_open_tasks,
                          config, started_by, stop_requested, reason_code, created_at_utc, updated_at_utc
                        ) VALUES (
                          :run_id, :status, :workspace_id, :dataset_sha256, :total_cases, :max_open,
                          CAST(:config AS jsonb), :started_by, false, NULL, :created, :created
                        )
                        """
                    ),
                    {
                        "run_id": run.run_id,
                        "status": run.status,
                        "workspace_id": run.workspace_id,
                        "dataset_sha256": run.dataset_sha256,
                        "total_cases": run.total_cases,
                        "max_open": run.max_open_tasks,
                        "config": json.dumps(run.config),
                        "started_by": run.started_by,
                        "created": run.created_at,
                    },
                )
                connection.execute(
                    text(
                        """
                        INSERT INTO public.consensus_experiment_cases (
                          run_id, case_id, ordinal, category, expected_consensus, status
                        ) VALUES (:run_id, :case_id, :ordinal, :category, :expected, 'pending')
                        """
                    ),
                    [
                        {
                            "run_id": case.run_id,
                            "case_id": case.case_id,
                            "ordinal": case.ordinal,
                            "category": case.category,
                            "expected": case.expected_consensus,
                        }
                        for case in cases
                    ],
                )
        except IntegrityError as exc:
            raise ExperimentError("EXPERIMENT_ALREADY_RUNNING") from exc

    def _one_run(self, where: str, params: dict[str, Any]) -> RunRow | None:
        from edgemint.building_blocks.sync_database import sync_transaction

        with sync_transaction() as connection:
            row = connection.execute(
                text(
                    f"SELECT {_RUN_COLUMNS} FROM public.consensus_experiment_runs {where} "  # noqa: S608
                    "ORDER BY created_at_utc DESC LIMIT 1"
                ),
                params,
            ).first()
        return _run_from_row(row) if row is not None else None

    def get_run(self, run_id: str) -> RunRow | None:
        return self._one_run("WHERE run_id = :run_id", {"run_id": run_id})

    def active_run(self) -> RunRow | None:
        return self._one_run("WHERE status IN ('running', 'stopping')", {})

    def latest_run(self) -> RunRow | None:
        return self._one_run("", {})

    def list_runs(self, limit: int) -> list[RunRow]:
        from edgemint.building_blocks.sync_database import sync_transaction

        with sync_transaction() as connection:
            rows = connection.execute(
                text(
                    f"SELECT {_RUN_COLUMNS} FROM public.consensus_experiment_runs "  # noqa: S608
                    "ORDER BY created_at_utc DESC LIMIT :limit"
                ),
                {"limit": limit},
            ).all()
        return [_run_from_row(row) for row in rows]

    def update_run(self, run_id: str, **fields: Any) -> RunRow | None:
        from edgemint.building_blocks.sync_database import sync_transaction

        assignments = ["updated_at_utc = CURRENT_TIMESTAMP"]
        params: dict[str, Any] = {"run_id": run_id}
        for name, value in fields.items():
            column = _RUN_FIELDS[name]
            if column == "config":
                assignments.append("config = CAST(:config AS jsonb)")
                params["config"] = json.dumps(value)
            else:
                assignments.append(f"{column} = :{name}")
                params[name] = value
        with sync_transaction() as connection:
            connection.execute(
                text(
                    "UPDATE public.consensus_experiment_runs SET "  # noqa: S608 - fixed column names
                    + ", ".join(assignments)
                    + " WHERE run_id = :run_id"
                ),
                params,
            )
        return self.get_run(run_id)

    def cases(self, run_id: str) -> list[CaseRow]:
        from edgemint.building_blocks.sync_database import sync_transaction

        with sync_transaction() as connection:
            rows = connection.execute(
                text(
                    f"SELECT {_CASE_COLUMNS} FROM public.consensus_experiment_cases "  # noqa: S608
                    "WHERE run_id = :run_id ORDER BY ordinal"
                ),
                {"run_id": run_id},
            ).all()
        return [_case_from_row(row) for row in rows]

    def update_case(self, run_id: str, case_id: str, **fields: Any) -> None:
        from edgemint.building_blocks.sync_database import sync_transaction

        assignments: list[str] = []
        params: dict[str, Any] = {"run_id": run_id, "case_id": case_id}
        for name, value in fields.items():
            column = _CASE_FIELDS[name]
            if column == "result":
                assignments.append("result = CAST(:result AS jsonb)")
                params["result"] = json.dumps(value, default=str)
            else:
                assignments.append(f"{column} = :{name}")
                params[name] = value
        if not assignments:
            return
        with sync_transaction() as connection:
            connection.execute(
                text(
                    "UPDATE public.consensus_experiment_cases SET "  # noqa: S608 - fixed column names
                    + ", ".join(assignments)
                    + " WHERE run_id = :run_id AND case_id = :case_id"
                ),
                params,
            )


# Dependencies (replaced in tests)


@dataclass(slots=True)
class Dependencies:
    create_task: Callable[[UUID, str], dict[str, Any]]
    task_row: Callable[[str], dict[str, Any] | None]
    cancel_task: Callable[[UUID, str], Any]
    delivered_ids: Callable[[], set[str] | None]
    available_atomic: Callable[[UUID], int]
    task_cost_atomic: Callable[[], int]
    grant: Callable[[UUID, int, str, str, str], None]
    max_grant_atomic: Callable[[], int]
    workspace_billable: Callable[[UUID], bool]
    consensus_enabled: Callable[[], bool]
    session_view: Callable[[str], dict[str, Any] | None]
    environment_allowed: Callable[[], bool]
    eligible_worker_count: Callable[[], int]


def _default_dependencies() -> Dependencies:
    from edgemint.dev import consensus_bridge, fixtures

    def create_task(workspace_id: UUID, prompt: str) -> dict[str, Any]:
        return fixtures.create_dev_task(workspace_id, task_type=dataset_module.TASK_TYPE, input_text=prompt)

    def cancel_task(workspace_id: UUID, task_id: str) -> Any:
        return fixtures.cancel_dev_task(workspace_id, task_id)

    def delivered_ids() -> set[str] | None:
        from edgemint.dev.assignment_bridge import fetch_delivered_assignment_ids_from_worker

        return fetch_delivered_assignment_ids_from_worker()

    def grant(workspace_id: UUID, amount_atomic: int, reason: str, granted_by: str, key: str) -> None:
        from edgemint.billing.customer_fibon_store import fibon_store

        fibon_store().grant(
            workspace_id,
            amount_atomic=amount_atomic,
            reason=reason,
            granted_by=granted_by,
            idempotency_key=key,
            monthly_allowance=fixtures.monthly_allowance_for(workspace_id),
            now=_now(),
        )

    def max_grant() -> int:
        from edgemint.billing.platform_settings import current_settings

        return int(current_settings().max_grant_atomic)

    def environment_allowed() -> bool:
        from edgemint.building_blocks.settings import get_settings

        return get_settings().environment in {"development", "test"}

    return Dependencies(
        create_task=create_task,
        task_row=fixtures.dev_task_by_id,
        cancel_task=cancel_task,
        delivered_ids=delivered_ids,
        available_atomic=fixtures.fibonai_available,
        task_cost_atomic=lambda: int(consensus_bridge.consensus_quote().charge_atomic),
        grant=grant,
        max_grant_atomic=max_grant,
        workspace_billable=lambda ws: fixtures._billing_ready(ws),  # noqa: SLF001 - same module family
        consensus_enabled=lambda: consensus_bridge.consensus_applies(dataset_module.TASK_TYPE),
        session_view=_session_view,
        environment_allowed=environment_allowed,
        eligible_worker_count=_eligible_worker_count,
    )


def _eligible_worker_count() -> int:
    """Independent eligible owners currently polling. Zero when the registry or database is unavailable."""
    from edgemint.consensus.config import current_config
    from edgemint.consensus.selection import eligibility
    from edgemint.dev.consensus_bridge import online_candidates

    try:
        report = eligibility(
            online_candidates(),
            task_type=dataset_module.TASK_TYPE,
            config=current_config(),
            now=_now(),
        )
    except Exception:
        return 0
    owners = {candidate.owner_principal_id for candidate in report.eligible if candidate.owner_principal_id}
    return len(owners)


def _preview(value: str | None) -> str | None:
    if value is None:
        return None
    collapsed = " ".join(value.split())
    return collapsed if len(collapsed) <= PREVIEW_CHARS else collapsed[:PREVIEW_CHARS] + "..."


def _session_view(task_id: str) -> dict[str, Any] | None:
    """Session, decision, responses and pairs of a task from the consensus store, or None."""
    from edgemint.dev import consensus_bridge

    repository = consensus_bridge.engine().repository
    session = repository.session_for_task(task_id)
    if session is None:
        return None
    decision = repository.decision(session.session_id)
    return {
        "session": session,
        "decision": decision,
        "responses": repository.responses(session.session_id),
        "pairs": repository.pairs(session.session_id),
        "assignments": repository.assignments(session.session_id),
    }


# Case evaluation


def judge_case(case: ExperimentCase, result: dict[str, Any]) -> str:
    """Verdict of one finished case against its ground truth (lexical, not semantic)."""
    if result.get("outcome") is None:
        return "no_result"
    reached = result["outcome"] in CONSENSUS_OUTCOMES
    if case.expected_consensus == dataset_module.EXPECT_DISAGREE:
        return "unexpected_agreement" if reached else "expected_disagreement"
    if reached:
        return "correct_agreement" if result.get("selectedMatchesExpected") is True else "false_agreement"
    valid_matches = [
        slot.get("matchesExpected") for slot in (result.get("slots") or {}).values() if slot.get("status") == "valid"
    ]
    if valid_matches and all(match is True for match in valid_matches):
        return "false_disagreement"
    return "disagreement_with_wrong_answer"


def build_case_result(case: ExperimentCase, view: dict[str, Any], task: dict[str, Any] | None) -> dict[str, Any]:
    session = view["session"]
    decision = view["decision"]
    slots: dict[str, Any] = {}
    assignment_ids: list[str] = []
    devices = {
        item.assignment_id: item.device_public_id
        for item in (view.get("assignments") or [])
        if getattr(item, "assignment_id", None)
    }
    for response in view["responses"]:
        matches = (
            answer_matches(case, response.response_text) if response.status == "valid" else None
        )
        assignment_ids.append(response.assignment_id)
        slots[response.slot] = {
            "status": response.status,
            "chars": len(response.response_text) if response.response_text is not None else None,
            "matchesExpected": matches,
            "preview": _preview(response.response_text),
            "validation": (response.validation or {}).get("reasons"),
            "deviceId": devices.get(response.assignment_id),
        }
    pairs: dict[str, Any] = {}
    for pair in view["pairs"]:
        evaluation = pair.evaluation or {}
        pairs[pair.pair] = {
            "status": evaluation.get("status"),
            "agree": evaluation.get("agree"),
            "similarityMilli": evaluation.get("similarityMilli"),
            "conflicts": evaluation.get("deterministicConflicts"),
            "reasons": evaluation.get("reasons"),
        }
    result: dict[str, Any] = {
        "sessionId": session.session_id,
        "sessionState": session.state.value,
        "sessionReason": session.reason_code,
        "slots": slots,
        "pairs": pairs,
        "assignmentIds": assignment_ids,
    }
    if decision is not None:
        selected_text = None
        for response in view["responses"]:
            if response.assignment_id == decision.selected_assignment_id:
                selected_text = response.response_text
        result.update(
            {
                "outcome": decision.outcome,
                "ambiguous": decision.ambiguous,
                "reason": decision.reason_code,
                "members": list(decision.members),
                "selectedSlot": decision.selected_slot,
                "selectedPreview": _preview(selected_text),
                "selectedMatchesExpected": (
                    answer_matches(case, selected_text) if decision.outcome in CONSENSUS_OUTCOMES else None
                ),
                "latencyMs": int((decision.decided_at - session.created_at).total_seconds() * 1000),
            }
        )
    else:
        result["failureCode"] = (task or {}).get("failureReasonCode") or session.reason_code
    result["verdict"] = judge_case(case, result)
    return result


# Report


def build_report(run: RunRow, cases: list[CaseRow]) -> dict[str, Any]:
    by_category: dict[str, Counter[str]] = defaultdict(Counter)
    totals: Counter[str] = Counter()
    outcomes: Counter[str] = Counter()
    failures: Counter[str] = Counter()
    latencies: list[int] = []
    for case in cases:
        category = by_category[case.category]
        category["cases"] += 1
        category[f"status_{case.status}"] += 1
        totals["cases"] += 1
        totals[f"status_{case.status}"] += 1
        if case.status == CASE_DECIDED:
            verdict = str(case.result.get("verdict") or "no_result")
            category[verdict] += 1
            totals[verdict] += 1
            outcomes[str(case.outcome)] += 1
            latency = case.result.get("latencyMs")
            if isinstance(latency, int):
                latencies.append(latency)
        elif case.status == CASE_FAILED:
            failures[str(case.result.get("failureCode") or case.outcome or "UNKNOWN")] += 1
    decided_expect_agree = sum(
        1 for case in cases if case.status == CASE_DECIDED and case.expected_consensus == "agree"
    )
    return {
        "run": run_record(run),
        "datasetVersion": dataset_module.DATASET_VERSION,
        "totals": dict(totals),
        "outcomes": dict(outcomes),
        "failureCodes": dict(failures),
        "categories": {name: dict(counter) for name, counter in sorted(by_category.items())},
        "rates": {
            "decidedExpectAgree": decided_expect_agree,
            "correctAgreement": totals["correct_agreement"],
            "falseAgreement": totals["false_agreement"],
            "falseDisagreement": totals["false_disagreement"],
            "disagreementWithWrongAnswer": totals["disagreement_with_wrong_answer"],
            "expectedDisagreement": totals["expected_disagreement"],
            "unexpectedAgreement": totals["unexpected_agreement"],
        },
        "latencyMs": {
            "count": len(latencies),
            "min": min(latencies) if latencies else None,
            "max": max(latencies) if latencies else None,
            "mean": sum(latencies) // len(latencies) if latencies else None,
            "p95": _percentile(latencies, 95),
        },
        "knownAnswer": _known_answer_summary(cases),
        "openEndedControls": _open_ended_summary(cases),
        "metrics": build_metrics(run, cases, latencies),
        "notes": [
            "Judged lexically against known answers; this is not a semantic accuracy measurement.",
            "false_disagreement: every valid phone answer matched the known answer but no consensus was reached.",
            "false_agreement: consensus selected an answer that does not match the known answer.",
            "unexpected_agreement on open_ended cases is informational, not a defect.",
            "Known-answer cases and open-ended controls are reported separately.",
        ],
    }


def _percentile(values: list[int], pct: int) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, (pct * len(ordered) + 99) // 100 - 1))
    return ordered[index]


def _unavailable(reason: str) -> dict[str, str]:
    return {"status": "unavailable", "reason": reason}


def _rate(numerator: int, denominator: int) -> dict[str, Any] | dict[str, str]:
    if denominator <= 0:
        return _unavailable("no decided cases in this group")
    return {"numerator": numerator, "denominator": denominator, "rate": numerator / denominator}


def _known_answer_summary(cases: list[CaseRow]) -> dict[str, Any]:
    known = [case for case in cases if case.expected_consensus == "agree"]
    decided = [case for case in known if case.status == CASE_DECIDED]
    return {
        "cases": len(known),
        "decided": len(decided),
        "correctAgreement": sum(1 for case in decided if case.result.get("verdict") == "correct_agreement"),
        "falseAgreement": sum(1 for case in decided if case.result.get("verdict") == "false_agreement"),
        "falseDisagreement": sum(1 for case in decided if case.result.get("verdict") == "false_disagreement"),
    }


def _open_ended_summary(cases: list[CaseRow]) -> dict[str, Any]:
    controls = [case for case in cases if case.category == "open_ended"]
    decided = [case for case in controls if case.status == CASE_DECIDED]
    return {
        "cases": len(controls),
        "decided": len(decided),
        "expectedDisagreement": sum(1 for case in decided if case.result.get("verdict") == "expected_disagreement"),
        "unexpectedAgreement": sum(1 for case in decided if case.result.get("verdict") == "unexpected_agreement"),
    }


def build_metrics(run: RunRow, cases: list[CaseRow], latencies: list[int]) -> dict[str, Any]:
    decided = [case for case in cases if case.status == CASE_DECIDED]
    known = [case for case in decided if case.expected_consensus == "agree"]
    consensus_ok = [case for case in decided if case.outcome in CONSENSUS_OUTCOMES]
    failed = [case for case in cases if case.status == CASE_FAILED]
    timeouts = [
        case
        for case in cases
        if "TIMEOUT" in str(case.result.get("failureCode") or case.outcome or "").upper()
        or any(
            str(slot.get("status")) == "timeout"
            for slot in (case.result.get("slots") or {}).values()
            if isinstance(slot, dict)
        )
    ]
    slot_rows = 0
    timeout_slots = 0
    devices: dict[str, int] = {}
    assignment_ids: list[str] = []
    for case in cases:
        slots = case.result.get("slots") or {}
        if isinstance(slots, dict):
            for slot in slots.values():
                if not isinstance(slot, dict):
                    continue
                slot_rows += 1
                if slot.get("status") == "timeout":
                    timeout_slots += 1
                device = slot.get("deviceId")
                if isinstance(device, str) and device:
                    devices[device] = devices.get(device, 0) + 1
        for assignment_id in case.result.get("assignmentIds") or []:
            assignment_ids.append(str(assignment_id))
    duplicate_assignments = len(assignment_ids) - len(set(assignment_ids))
    funding = run.config.get("funding") if isinstance(run.config, dict) else None
    reward = _unavailable("settlement is intent-only; no live reward ledger movement is recorded")
    if isinstance(funding, dict) and "grantedAtomic" in funding and "neededAtomic" in funding:
        reward = {
            "neededAtomic": funding.get("neededAtomic"),
            "grantedAtomic": funding.get("grantedAtomic"),
            "availableBeforeAtomic": funding.get("availableBeforeAtomic"),
            "taskCostAtomic": funding.get("taskCostAtomic"),
            "note": "test FIBON grant only; real settlement stays disabled",
        }
    return {
        "consensusSuccessRate": _rate(len(consensus_ok), len(decided)),
        "expectedAnswerAccuracy": _rate(
            sum(1 for case in known if case.result.get("selectedMatchesExpected") is True),
            len(known),
        ),
        "falseConsensusRate": _rate(
            sum(1 for case in known if case.result.get("verdict") == "false_agreement"),
            len(known),
        ),
        "falseRejectionRate": _rate(
            sum(1 for case in known if case.result.get("verdict") == "false_disagreement"),
            len(known),
        ),
        "unresolvedConsensusRate": _rate(len(failed), len(cases)),
        "averageLatencyMs": (sum(latencies) // len(latencies)) if latencies else _unavailable("no decided latency"),
        "p95LatencyMs": _percentile(latencies, 95) if latencies else _unavailable("no decided latency"),
        "workerTimeoutRate": _rate(timeout_slots, slot_rows) if slot_rows else _unavailable("no slot outcomes recorded"),
        "perWorkerParticipation": devices or _unavailable("device ids were not stored on case results"),
        "duplicateAssignments": duplicate_assignments if assignment_ids else _unavailable("assignment ids were not stored"),
        "duplicateSettlements": _unavailable("settlement plans are unique per session; live settlement is disabled"),
        "restartRecoverySuccess": _unavailable("restart recovery is verified by automated tests, not by this run counter"),
        "testRewardAccounting": reward,
        "timeoutCases": len(timeouts),
        "lexicalJudgement": True,
        "semanticAccuracy": _unavailable("lexical matching is not a semantic accuracy measurement"),
    }


def run_record(run: RunRow) -> dict[str, Any]:
    return {
        "runId": run.run_id,
        "status": run.status,
        "workspaceId": str(run.workspace_id),
        "datasetSha256": run.dataset_sha256,
        "totalCases": run.total_cases,
        "maxOpenTasks": run.max_open_tasks,
        "startedBy": run.started_by,
        "stopRequested": run.stop_requested,
        "reasonCode": run.reason_code,
        "createdAt": run.created_at.isoformat(),
        "updatedAt": run.updated_at.isoformat(),
        "finishedAt": run.finished_at.isoformat() if run.finished_at else None,
        "config": run.config,
    }


# Runner


class ConsensusExperiment:
    def __init__(
        self,
        store: ExperimentStore,
        dependencies: Dependencies | None = None,
        *,
        poll_seconds: float = POLL_SECONDS,
    ) -> None:
        self.store = store
        self._deps = dependencies
        self._poll_seconds = poll_seconds
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._halt = threading.Event()
        self._capacity_failures = 0
        self._create_failures = 0
        self._tick_errors = 0
        self._disconnect_ticks = 0
        self._counted_failures: set[str] = set()

    @property
    def deps(self) -> Dependencies:
        if self._deps is None:
            self._deps = _default_dependencies()
        return self._deps

    # Public operations

    def start(
        self,
        *,
        started_by: str,
        workspace_id: UUID | None = None,
        max_open_tasks: int = DEFAULT_MAX_OPEN,
        max_cases: int | None = None,
        begin: bool = True,
    ) -> RunRow:
        from edgemint.dev import fixtures

        deps = self.deps
        if not deps.environment_allowed():
            raise ExperimentError("EXPERIMENT_DEV_ONLY", "the experiment runs only in development or test", 403)
        if not 1 <= max_open_tasks <= MAX_OPEN_LIMIT:
            raise ExperimentError("EXPERIMENT_MAX_OPEN_INVALID", f"1..{MAX_OPEN_LIMIT}", 422)
        if not deps.consensus_enabled():
            self._log("error", "runner.start_rejected", "consensus is disabled for text.direct", error_code="CONSENSUS_DISABLED")
            raise ExperimentError("CONSENSUS_DISABLED", "enable the consensus policy first")
        workspace = workspace_id or fixtures.DEV_WORKSPACE_STAGING
        if not deps.workspace_billable(workspace):
            self._log(
                "error",
                "runner.start_rejected",
                "workspace cannot hold FIBON credit",
                error_code="EXPERIMENT_WORKSPACE_NOT_BILLABLE",
                workspaceId=str(workspace),
            )
            raise ExperimentError("EXPERIMENT_WORKSPACE_NOT_BILLABLE", "use a dev or signup workspace", 422)
        eligible = deps.eligible_worker_count()
        if eligible < MIN_ELIGIBLE_WORKERS:
            self._log(
                "error",
                "runner.start_rejected",
                NO_ELIGIBLE_WORKERS_DETAIL,
                error_code="NO_ELIGIBLE_WORKERS",
                eligibleWorkers=eligible,
            )
            raise ExperimentError("NO_ELIGIBLE_WORKERS", NO_ELIGIBLE_WORKERS_DETAIL)
        active = self.store.active_run()
        if active is not None:
            raise ExperimentError("EXPERIMENT_ALREADY_RUNNING", active.run_id)
        cases = list(dataset_module.dataset())
        if max_cases is not None:
            if not 1 <= max_cases <= len(cases):
                raise ExperimentError("EXPERIMENT_MAX_CASES_INVALID", f"1..{len(cases)}", 422)
            cases = cases[:max_cases]
        run_id = f"exp_{secrets.token_hex(6)}"
        now = _now()
        run = RunRow(
            run_id=run_id,
            status=RUNNING,
            workspace_id=workspace,
            dataset_sha256=dataset_module.dataset_sha256(),
            total_cases=len(cases),
            max_open_tasks=max_open_tasks,
            config={
                "datasetVersion": dataset_module.DATASET_VERSION,
                "taskType": dataset_module.TASK_TYPE,
                "funding": None,
                "maxCases": len(cases),
                "eligibleWorkersAtStart": eligible,
            },
            started_by=started_by,
            stop_requested=False,
            reason_code=None,
            created_at=now,
            updated_at=now,
        )
        rows = [
            CaseRow(run_id, case.case_id, index, case.category, case.expected_consensus)
            for index, case in enumerate(cases)
        ]
        # Claim the single active-run slot before any grant, so a losing concurrent Start cannot fund.
        self.store.create_run(run, rows)
        try:
            funding = self._fund(run_id, workspace, len(cases), started_by)
        except ExperimentError:
            self._finish(run_id, FAILED, "EXPERIMENT_FUNDING_FAILED")
            raise
        updated = self.store.update_run(run_id, config={**run.config, "funding": funding})
        if updated is not None:
            run = updated
        self._capacity_failures = self._create_failures = self._tick_errors = self._disconnect_ticks = 0
        self._counted_failures = set()
        self._log(
            "info",
            "runner.started",
            f"experiment started with {len(rows)} cases",
            run_id=run_id,
            outcome="success",
            maxOpenTasks=max_open_tasks,
            workspaceId=str(workspace),
            datasetSha256=run.dataset_sha256,
            funding=funding,
            startedBy=started_by,
        )
        if begin:
            self._ensure_thread(run_id)
        return run

    def request_stop(self) -> RunRow:
        active = self.store.active_run()
        if active is None:
            raise ExperimentError("EXPERIMENT_NOT_RUNNING", status=404)
        updated = (
            self.store.update_run(
                active.run_id, stop_requested=True, status=STOPPING, reason_code="STOPPED_BY_ADMIN"
            )
            or active
        )
        self._log(
            "warn",
            "runner.stop_requested",
            "stop requested: no new tasks; undelivered tasks of this run are cancelled",
            run_id=active.run_id,
        )
        self._ensure_thread(active.run_id)
        return updated

    def status(self, run_id: str | None = None) -> dict[str, Any]:
        run = self.store.get_run(run_id) if run_id else (self.store.active_run() or self.store.latest_run())
        if run is None:
            return {
                "run": None,
                "progress": None,
                "eligibleWorkers": self.deps.eligible_worker_count(),
                "noEligibleWorkersMessage": NO_ELIGIBLE_WORKERS_DETAIL,
            }
        cases = self.store.cases(run.run_id)
        counts = Counter(case.status for case in cases)
        verdicts = Counter(
            str(case.result.get("verdict")) for case in cases if case.status == CASE_DECIDED and case.result
        )
        return {
            "run": run_record(run),
            "progress": {
                "total": len(cases),
                "pending": counts[CASE_PENDING],
                "open": counts[CASE_CREATED],
                "decided": counts[CASE_DECIDED],
                "failed": counts[CASE_FAILED],
                "cancelled": counts[CASE_CANCELLED],
                "verdicts": dict(verdicts),
            },
            "running": run.status in ACTIVE_STATUSES,
            "eligibleWorkers": self.deps.eligible_worker_count(),
            "noEligibleWorkersMessage": NO_ELIGIBLE_WORKERS_DETAIL,
        }

    def report(self, run_id: str | None = None) -> dict[str, Any]:
        run = self.store.get_run(run_id) if run_id else (self.store.active_run() or self.store.latest_run())
        if run is None:
            raise ExperimentError("EXPERIMENT_NOT_FOUND", status=404)
        cases = self.store.cases(run.run_id)
        report = build_report(run, cases)
        by_id = {case.case_id: case for case in dataset_module.dataset()}
        report["cases"] = [
            {
                **by_id[row.case_id].record(),
                "status": row.status,
                "taskId": row.task_id,
                "sessionId": row.session_id,
                "outcome": row.outcome,
                "verdict": row.result.get("verdict"),
                "failureCode": row.result.get("failureCode"),
                "latencyMs": row.result.get("latencyMs"),
                "pairs": row.result.get("pairs"),
                "slots": row.result.get("slots"),
                "selectedPreview": row.result.get("selectedPreview"),
            }
            for row in cases
            if row.case_id in by_id
        ]
        return report

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        return [run_record(run) for run in self.store.list_runs(limit)]

    def resume_active_run(self) -> str | None:
        """After a restart: continue the active run. Called once when the api-gateway starts."""
        active = self.store.active_run()
        if active is None:
            return None
        self._log(
            "warn",
            "runner.resumed",
            "active experiment found after a restart; continuing",
            run_id=active.run_id,
            status=active.status,
        )
        self._ensure_thread(active.run_id)
        return active.run_id

    # Funding

    def _fund(self, run_id: str, workspace: UUID, cases: int, started_by: str) -> dict[str, int]:
        deps = self.deps
        cost = deps.task_cost_atomic()
        needed = cases * cost
        available = deps.available_atomic(workspace)
        shortfall = max(0, needed - available)
        granted = 0
        index = 0
        limit = deps.max_grant_atomic()
        while shortfall > 0:
            chunk = min(shortfall, limit)
            index += 1
            try:
                deps.grant(workspace, chunk, f"consensus experiment {run_id} test credit", started_by, f"exp-{run_id}-{index}")
            except Exception as exc:
                self._log(
                    "error",
                    "runner.funding_failed",
                    "test credit could not be granted",
                    run_id=run_id,
                    outcome="failure",
                    error_code="EXPERIMENT_FUNDING_FAILED",
                    exc=exc,
                    shortfallAtomic=shortfall,
                )
                raise ExperimentError("EXPERIMENT_FUNDING_FAILED", str(exc)[:200]) from exc
            granted += chunk
            shortfall -= chunk
        if granted:
            self._log(
                "info",
                "runner.funds_granted",
                "test credit granted to the experiment workspace",
                run_id=run_id,
                outcome="success",
                grantedAtomic=granted,
                neededAtomic=needed,
                availableBeforeAtomic=available,
            )
        return {"neededAtomic": needed, "availableBeforeAtomic": available, "grantedAtomic": granted, "taskCostAtomic": cost}

    # Thread

    def _ensure_thread(self, run_id: str | None = None) -> None:
        del run_id  # the loop follows whichever run is active
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._halt.clear()
            self._thread = threading.Thread(target=self._loop, name="consensus-experiment", daemon=True)
            self._thread.start()

    def shutdown(self, timeout: float = 5.0) -> None:
        self._halt.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout)

    def _loop(self) -> None:
        while not self._halt.is_set():
            with self._lock:
                active = self.store.active_run()
                if active is None:
                    self._thread = None
                    return
            run_id = active.run_id
            try:
                self.tick(run_id)
                self._tick_errors = 0
            except Exception as exc:
                self._tick_errors += 1
                self._log(
                    "error",
                    "runner.tick_failed",
                    "experiment tick raised",
                    run_id=run_id,
                    outcome="failure",
                    exc=exc,
                    consecutive=self._tick_errors,
                )
                if self._tick_errors >= CONSECUTIVE_TICK_ERRORS_TO_FAIL:
                    with self._lock:
                        self._finish(run_id, FAILED, "RUNNER_ERROR")
                    continue
            self._halt.wait(self._poll_seconds)

    # One step

    def tick(self, run_id: str, now: datetime | None = None) -> RunRow | None:
        with self._lock:
            run = self.store.get_run(run_id)
            if run is None or run.status not in ACTIVE_STATUSES:
                return run
            now = now or _now()
            self._refresh_open_cases(run, now)
            run = self.store.get_run(run_id) or run
            if run.status not in ACTIVE_STATUSES:
                return run
            cases = self.store.cases(run_id)
            if run.stop_requested:
                self._cancel_undelivered(run, cases)
                cases = self.store.cases(run_id)
                if not any(case.status == CASE_CREATED for case in cases):
                    return self._finish(run_id, STOPPED, run.reason_code or "STOPPED_BY_ADMIN")
                return run
            if self.deps.eligible_worker_count() < MIN_ELIGIBLE_WORKERS:
                self._disconnect_ticks += 1
                if self._disconnect_ticks >= CONSECUTIVE_DISCONNECT_TICKS_TO_STOP:
                    self._begin_stop(run.run_id, "NO_ELIGIBLE_WORKERS", NO_ELIGIBLE_WORKERS_DETAIL)
                    return self.store.get_run(run_id)
            else:
                self._disconnect_ticks = 0
            self._create_tasks(run, cases)
            cases = self.store.cases(run_id)
            run = self.store.get_run(run_id) or run
            if run.status not in ACTIVE_STATUSES:
                return run
            if all(case.status in CASE_TERMINAL for case in cases):
                return self._finish(run_id, COMPLETED, None)
            return run

    def _case_definition(self, case_id: str) -> ExperimentCase | None:
        return dataset_module.case_by_id(case_id)

    def _refresh_open_cases(self, run: RunRow, now: datetime) -> None:
        deps = self.deps
        for row in self.store.cases(run.run_id):
            if row.status != CASE_CREATED or row.task_id is None:
                continue
            definition = self._case_definition(row.case_id)
            if definition is None:
                continue
            task = deps.task_row(row.task_id)
            view = deps.session_view(row.task_id)
            if view is None:
                if task is None:
                    self._close_case(run, row, CASE_FAILED, "TASK_MISSING", {"failureCode": "TASK_MISSING"}, now)
                elif str(task.get("lifecycleStatus")) in {"failed", "cancelled", "expired", "succeeded"}:
                    self._close_case(
                        run, row, CASE_FAILED, "NO_CONSENSUS_SESSION", {"failureCode": "NO_CONSENSUS_SESSION"}, now
                    )
                continue
            session = view["session"]
            if view["decision"] is not None:
                result = build_case_result(definition, view, task)
                self._close_case(run, row, CASE_DECIDED, str(result.get("outcome")), result, now)
            elif session.state.value == "cancelled":
                self._close_case(run, row, CASE_CANCELLED, "CANCELLED", {"sessionId": session.session_id}, now)
            elif session.state.value in _NO_DECISION_FAILED_STATES and session.reason_code:
                result = build_case_result(definition, view, task)
                self._close_case(run, row, CASE_FAILED, str(session.reason_code), result, now)

    def _close_case(
        self, run: RunRow, row: CaseRow, status: str, outcome: str | None, result: dict[str, Any], now: datetime
    ) -> None:
        self.store.update_case(
            run.run_id, row.case_id, status=status, outcome=outcome, result=result, decided_at=now
        )
        level = "info" if status == CASE_DECIDED else "warn"
        self._log(
            level,
            "runner.case_closed",
            f"case {row.case_id} {status}: {outcome}",
            run_id=run.run_id,
            task_id=row.task_id,
            session_id=row.session_id,
            outcome="success" if status == CASE_DECIDED else "failure",
            error_code=None if status == CASE_DECIDED else (outcome or None),
            caseId=row.case_id,
            category=row.category,
            verdict=result.get("verdict"),
            consensusOutcome=result.get("outcome"),
            latencyMs=result.get("latencyMs"),
        )
        if status == CASE_FAILED and outcome == "CAPACITY_INSUFFICIENT_ELIGIBLE_WORKERS":
            self._capacity_failures += 1
            if self._capacity_failures >= CONSECUTIVE_CAPACITY_FAILURES_TO_STOP:
                self._begin_stop(run.run_id, "NO_ELIGIBLE_WORKERS", "fewer than three eligible phones kept timing out")
        elif status == CASE_DECIDED:
            self._capacity_failures = 0

    def _cancel_undelivered(self, run: RunRow, cases: list[CaseRow]) -> None:
        deps = self.deps
        delivered = deps.delivered_ids()
        if delivered is None:
            self._log(
                "error",
                "runner.stop_delivery_unknown",
                "worker-registry unreachable; cancelling nothing so no running phone loses its task",
                run_id=run.run_id,
                outcome="failure",
                throttle_seconds=30,
            )
            return
        for row in cases:
            if row.status != CASE_CREATED or row.task_id is None:
                continue
            handed_out = any(
                item == row.task_id or item.startswith(f"{row.task_id}.") for item in delivered
            )
            view = deps.session_view(row.task_id)
            owned = False
            try:
                from edgemint.dev.assignment_leases import task_is_owned

                owned = task_is_owned(row.task_id)
            except Exception:
                owned = True  # uncertain: do not cancel
            if handed_out or owned or (view is not None and view["responses"]):
                continue
            try:
                deps.cancel_task(run.workspace_id, row.task_id)
            except Exception as exc:
                self._log(
                    "error",
                    "runner.cancel_failed",
                    "could not cancel an undelivered task",
                    run_id=run.run_id,
                    task_id=row.task_id,
                    outcome="failure",
                    exc=exc,
                    caseId=row.case_id,
                )
                continue
            self.store.update_case(run.run_id, row.case_id, status=CASE_CANCELLED, outcome="CANCELLED_BY_STOP")
            self._log(
                "info",
                "runner.case_cancelled",
                f"case {row.case_id} cancelled before any phone received it",
                run_id=run.run_id,
                task_id=row.task_id,
                caseId=row.case_id,
            )

    def _create_tasks(self, run: RunRow, cases: list[CaseRow]) -> None:
        deps = self.deps
        open_count = sum(1 for case in cases if case.status == CASE_CREATED)
        for row in cases:
            if open_count >= run.max_open_tasks:
                return
            if row.status != CASE_PENDING:
                continue
            definition = self._case_definition(row.case_id)
            if definition is None:
                self.store.update_case(run.run_id, row.case_id, status=CASE_FAILED, outcome="CASE_UNKNOWN")
                continue
            if not deps.consensus_enabled():
                self._begin_stop(run.run_id, "CONSENSUS_DISABLED", "consensus was switched off during the run")
                return
            if deps.available_atomic(run.workspace_id) < deps.task_cost_atomic():
                self._log(
                    "error",
                    "runner.insufficient_funds",
                    "not enough FIBON to create the next task; run stopped",
                    run_id=run.run_id,
                    outcome="failure",
                    error_code="INSUFFICIENT_FUNDS",
                    caseId=row.case_id,
                )
                self._begin_stop(run.run_id, "INSUFFICIENT_FUNDS", "workspace balance is below one task")
                return
            try:
                task = deps.create_task(run.workspace_id, definition.prompt)
            except Exception as exc:
                self._create_failures += 1
                code = exc.args[0] if exc.args and isinstance(exc.args[0], str) else type(exc).__name__
                self.store.update_case(
                    run.run_id,
                    row.case_id,
                    status=CASE_FAILED,
                    outcome="TASK_CREATE_FAILED",
                    result={"failureCode": str(code)[:96]},
                )
                self._log(
                    "error",
                    "runner.task_create_failed",
                    "portal task creation failed",
                    run_id=run.run_id,
                    outcome="failure",
                    error_code=str(code)[:96],
                    exc=exc,
                    caseId=row.case_id,
                )
                if self._create_failures >= CONSECUTIVE_CREATE_FAILURES_TO_STOP:
                    self._begin_stop(run.run_id, "TASK_CREATE_FAILED", "task creation failed repeatedly")
                    return
                continue
            self._create_failures = 0
            self.store.update_case(
                run.run_id,
                row.case_id,
                status=CASE_CREATED,
                task_id=str(task["id"]),
                session_id=task.get("consensusSessionId"),
                created_at=_now(),
            )
            open_count += 1
            self._log(
                "info",
                "runner.case_created",
                f"case {row.case_id} created",
                run_id=run.run_id,
                task_id=str(task["id"]),
                session_id=task.get("consensusSessionId"),
                outcome="success",
                caseId=row.case_id,
                category=row.category,
            )

    def _begin_stop(self, run_id: str, reason_code: str, message: str) -> None:
        """System-initiated stop: same path as the admin Stop (cancel undelivered, let running finish)."""
        current = self.store.get_run(run_id)
        if current is None or current.status not in ACTIVE_STATUSES or current.stop_requested:
            return
        self.store.update_run(run_id, stop_requested=True, status=STOPPING, reason_code=reason_code)
        self._log("error", "runner.auto_stop", message, run_id=run_id, outcome="failure", error_code=reason_code)

    def _finish(self, run_id: str, status: str, reason_code: str | None) -> RunRow | None:
        current = self.store.get_run(run_id)
        if current is None or current.status not in ACTIVE_STATUSES:
            return current
        if status in {STOPPED, FAILED}:
            for row in self.store.cases(run_id):
                if row.status == CASE_PENDING:
                    self.store.update_case(run_id, row.case_id, status=CASE_CANCELLED, outcome="NOT_STARTED")
        finished = self.store.update_run(run_id, status=status, reason_code=reason_code, finished_at=_now())
        self._log(
            "info" if status in {COMPLETED, STOPPED} and reason_code in {None, "STOPPED_BY_ADMIN"} else "error",
            f"runner.{status}",
            f"experiment {status}",
            run_id=run_id,
            outcome="success" if status == COMPLETED else "failure" if status == FAILED else "none",
            error_code=reason_code if reason_code not in {None, "STOPPED_BY_ADMIN"} else None,
            reasonCode=reason_code,
        )
        return finished

    def _log(self, level: str, code: str, message: str, *, run_id: str | None = None, **fields: Any) -> None:
        log_event(level, "runner", code, message, run_id=run_id, **fields)


# Process-wide instance

_lock = threading.Lock()
_experiment: ConsensusExperiment | None = None


def experiment() -> ConsensusExperiment:
    global _experiment
    with _lock:
        if _experiment is None:
            from edgemint.building_blocks.sync_database import sync_database_configured

            store: ExperimentStore = SqlExperimentStore() if sync_database_configured() else MemoryExperimentStore()
            _experiment = ConsensusExperiment(store)
        return _experiment


def use_experiment_for_tests(replacement: ConsensusExperiment | None) -> None:
    global _experiment
    with _lock:
        _experiment = replacement
