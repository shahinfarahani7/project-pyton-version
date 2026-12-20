# Phase 10 — FibonAI Fixed Three-Worker Consensus (MVP)

> **Authority:** user-approved plan (2026-12-19) with mandatory safeguards, revised the same day to a model-free comparison; [docs/consensus/FibonAI-MVP-Consensus-Implementation-Report.md](../../docs/consensus/FibonAI-MVP-Consensus-Implementation-Report.md)
> **Last updated:** 2026-12-20
> **Scope note:** dev dispatch path only (`src/backend/edgemint/dev/`). The formal PostgreSQL assignment path is unchanged. Consensus, reference tasks, reputation updates and real token settlement are disabled by default. The backend runs **no ML model**: agreement is lexical (Jaccard plus Levenshtein) plus deterministic task rules, and the figures measured for it are lexical agreement against hand-written labels, not semantic accuracy. Conflicts with `production/canonical-decisions.yaml` (`token.enabled: false`) are recorded as `docs/modules/CONFLICTS.md` C-24.

## Summary

| Task | Status | Evidence |
|------|--------|----------|
| P10-CNS-01 Secure worker result upload | done | `src/backend/edgemint/security/assignment_capability.py`, `src/backend/tests/consensus/test_assignment_capability.py` (IMPLEMENTED_DEV_ONLY) |
| P10-CNS-02 Policy, invariants and frozen snapshot | done | `dsl/policies/consensus/fibonai-mvp-consensus-v1.yaml`, `dsl/schemas/consensuspolicy.schema.json`, `src/backend/tests/consensus/test_config.py` (IMPLEMENTED_DEV_ONLY) |
| P10-CNS-03 Lexical comparison, deterministic checks, decision table, validation | done | `src/backend/edgemint/consensus/{similarity,deterministic_checks,agreement,decision,validation}.py`, tests in `src/backend/tests/consensus/` (IMPLEMENTED_DEV_ONLY) |
| P10-CNS-04 Engine, selection, settlement plan, reputation, reference tasks | done | `src/backend/edgemint/consensus/engine.py`, `src/backend/tests/consensus/test_engine.py` (IMPLEMENTED_DEV_ONLY) |
| P10-CNS-05 Migration 054 and PostgreSQL repository | done | `database/sql/054_fibonai_consensus.sql`; scratch PostgreSQL 18.7, `src/backend/tests/consensus/test_consensus_postgres.py` 6 passed, 0 skipped (IMPLEMENTED_DEV_ONLY; no real database) |
| P10-CNS-06 Dev dispatch integration and flag-off regression | done | `src/backend/edgemint/dev/consensus_bridge.py`, `src/backend/tests/consensus/test_dev_integration.py` (IMPLEMENTED_DEV_ONLY; live phones NOT RUN) |
| P10-CNS-07 Calibration and benchmarks (deterministic) | done | `tools/consensus_calibration.py`, `artifacts/consensus/calibration-deterministic-2026-12-19.json` |
| P10-CNS-08 Real token settlement | blocked | not approved; `OnchainSettlementExecutor` raises `SETTLEMENT_ONCHAIN_BLOCKED` |
| P10-CNS-09 Persistent assignment recovery | done | `consensus_bridge.recover_pinned_assignments`, `src/backend/tests/consensus/test_dev_integration.py`, `test_consensus_postgres.py` (IMPLEMENTED_DEV_ONLY) |
| P10-CNS-10 Consensus test logs | done | `database/sql/055_consensus_events.sql`, `src/backend/edgemint/consensus/event_log.py`, `src/backend/tests/consensus/test_event_log.py`, `test_event_log_postgres.py` (IMPLEMENTED_DEV_ONLY) |
| P10-CNS-11 100-task experiment with Start/Stop | done | `src/backend/edgemint/dev/consensus_experiment.py`, `src/apps/operations-portal/src/pages/ConsensusExperimentPage.vue`, `src/backend/tests/consensus/test_experiment_runner.py` (IMPLEMENTED_DEV_ONLY; real-phone run NOT RUN) |
| P10-CNS-12 Restart-safe worker queue | done | `src/backend/edgemint/dev/queue_recovery.py`, `src/backend/tests/consensus/test_queue_recovery.py` (IMPLEMENTED_DEV_ONLY) |
| P10-CNS-13 Pre-experiment hardening | done | `database/sql/056_dev_restart_recovery.sql`, `assignment_leases.py`, `durable_inputs.py`, `test_restart_lifecycle.py`, `test_restart_recovery_postgres.py` (IMPLEMENTED_DEV_ONLY; real devices BLOCKED) |
| P10-CNS-14 Final software acceptance audit | done | Report section 18; consensus Postgres suite 389 passed, 0 skipped (IMPLEMENTED_DEV_ONLY; real devices BLOCKED) |

**Verification (2026-12-19):**

- `pytest -q tests` from `src/backend`, no database: 1207 passed, 29 skipped (23 pre-existing, 6 PostgreSQL consensus).
- `pytest -q tests/consensus`: 255 passed, 6 skipped without a database; **261 passed, 0 skipped** against the scratch PostgreSQL 18.7.
- `ruff check .` and `mypy edgemint` (284 files): clean.
- `bash tools/validate_all.sh`: see the report, section 8.2 (run in an isolated clone because of C-21; `verify_vectors.py` fails identically at baseline `c1dd08e` when the backend modules are importable).
- Pre-existing failures, not caused by this work: `tests/e2e/result_verification.py`, two API-key wait tests in `src/backend/tests/dev/test_portal_api.py`.

### P10-CNS-01 — Secure worker result upload

**Status:** done

**Scope:** assignment-scoped HMAC capability token minted at claim by worker-registry for the server-resolved device and embedded in `outputUploadUrl`; api-gateway verifies it. Rewards follow the token device, never `metrics.deviceId`. Optional strict mode `EDGEMINT_ASSIGNMENT_CAPABILITY_REQUIRED`.

**Evidence:** `src/backend/edgemint/security/assignment_capability.py`, `src/backend/edgemint/dev/dev_worker_api.py`, `src/backend/edgemint/dev/worker_assignments.py`, `src/backend/tests/consensus/test_assignment_capability.py` (token required, wrong or foreign token, tampered and expired token, strict mode, reward to the token device) and `test_dev_integration.py::test_consensus_upload_requires_the_slot_token`.

### P10-CNS-02 — Policy and invariants

**Status:** done

**Scope:** weights (sum 1000), threshold, `maximumComparisonChars`, `comparisonTimeBudgetMs`, `normalizationVersion`, `taskRequiredFields` and `maximumComparisonAttempts` are validated and frozen in each session's snapshot. A snapshot from the earlier ML design is rejected.

**Evidence:** `src/backend/edgemint/consensus/config.py`, `src/backend/tests/consensus/test_config.py` (C29 cases, configurable weights and threshold, no ML keys, incompatible old snapshot), `tools/validate_dsl.py` passing with the `ConsensusPolicy` schema.

### P10-CNS-03 — Decision core

**Status:** done

**Scope:** NFKC and Persian or Arabic folding, Jaccard, exact bit-parallel Levenshtein, the integer formula `(600*Jaccard + 400*Levenshtein) // 1000`, a subset-based conflict rule for numbers, units, dates, times, identifiers, booleans, negation, antonyms, labels and JSON, and typed comparison failures that are never agreement. Negation words are never removed.

**Evidence:** `src/backend/tests/consensus/test_similarity.py`, `test_deterministic_checks.py`, `test_agreement.py` (including `KNOWN LIMITATION` tests), `test_decision_table.py`, `test_validation.py`.

### P10-CNS-04 — Engine

**Status:** done

**Evidence:** `src/backend/tests/consensus/test_engine.py` (C01–C23, C26–C35, flaky-comparator outage tests, classification, structured and Persian sessions, over-limit response, no-network test) with the in-memory store.

### P10-CNS-05 — PostgreSQL schema and repository

**Status:** done

**Evidence:** `database/sql/054_fibonai_consensus.sql` passes `tools/validate_sql.py` and applies cleanly after 001–053 on `postgres:18-bookworm` (PostgreSQL 18.7, scratch container, removed afterwards). `src/backend/tests/consensus/test_consensus_postgres.py`: 6 passed, 0 skipped (a fourth slot, duplicate device or owner and immutable decisions are rejected by the database; concurrent finalization yields one decision; duplicate responses are ignored; recovery reads from PostgreSQL). `test_fibon_postgres.py` 5 passed. Not applied to any real database.

### P10-CNS-06 — Dev integration

**Status:** done

**Evidence:** `src/backend/tests/consensus/test_dev_integration.py` (flag-off single-worker dispatch, completion and settlement unchanged; flag-on end-to-end in one process).

### P10-CNS-07 — Calibration and benchmarks

**Status:** done

**Evidence:** `tools/consensus_calibration.py` over 111 hand-labelled synthetic pairs (`src/backend/tests/consensus/fixtures/calibration/pairs.jsonl`), artifact `artifacts/consensus/calibration-deterministic-2026-12-19.json`. All pairs: 3 false agreements (role swaps), 34 false disagreements, precision 0.83, recall 0.31; latency p50 0.096 ms, p95 0.163 ms, max 0.204 ms per pair; about 43 ms at the 10,000-character limit. These are lexical agreement against labels, not semantic accuracy. `test_calibration_dataset.py` protects the dataset shape and the report arithmetic. No ML dependency or model download exists or is needed.

### P10-CNS-08 — Real settlement

**Status:** blocked

**Evidence:** policy schema pins `enableRealTokenSettlement: false` and `settlement: intent_only`; config validation rejects other values.

### P10-CNS-09 — Persistent assignment recovery

**Status:** done

**Scope:** the worker-registry sweep re-queues unanswered pinned slots of sessions in `collecting_responses` from `consensus_assignments`. It never selects a worker, changes a device or creates an assignment, so it cannot produce a fourth slot. No schema change. Duplicates are ignored.

**Evidence:** `src/backend/tests/consensus/test_dev_integration.py` (restart mid-collection, slot already answered, replayed and duplicate uploads, past deadline, finished session, flag off, sweep wiring) and `test_consensus_postgres.py::test_recovery_requeues_only_unanswered_slots_from_postgres`.

### P10-CNS-10 — Consensus test logs

**Status:** done

**Scope:** `log_event` writes a Python log line and a row in `public.consensus_events` (migration 055). A background writer (bounded queue 5000, batches of 100) never raises into the caller; drops and failed writes are counted in `metrics`. Forbidden keys (text, prompt, response, token, password) are stripped and values are bounded, so no response text is stored. Retention is 30 days. Operator endpoints list, summarize and purge events.

**Evidence:** `src/backend/tests/consensus/test_event_log.py`; `test_event_log_postgres.py` 8 passed on a scratch PostgreSQL 18 (migrations 001-055, 055 applied twice: idempotent).

### P10-CNS-11 — 100-task ground-truth experiment

**Status:** done

**Scope:** 100 cases (fact_word 25, arithmetic 20, quantity 10, yes_no 15, sentence 15, ordering 5, open_ended 10 as a control group without a known answer). Start funds the experiment workspace through the existing grant path, then creates tasks within `maxOpenTasks`. Stop halts new creation and cancels this run's tasks that no phone has received; running ones finish. Auto-stop reasons: NO_ELIGIBLE_WORKERS, INSUFFICIENT_FUNDS, TASK_CREATE_FAILED, CONSENSUS_DISABLED, RUNNER_ERROR. Verdicts are lexical against the expected answer, not a semantic accuracy figure.

**Evidence:** `test_experiment_dataset.py`, `test_experiment_runner.py`, `test_experiment_integration.py`, `test_experiment_gateway_api.py`, `src/backend/tests/operations/test_consensus_experiment_api.py`, `ConsensusExperimentPage.test.js`.

### P10-CNS-12 — Restart-safe worker queue

**Status:** done

**Scope:** the in-memory dev queue is rebuilt by the worker-registry at start-up and every 30 s from persisted portal task rows (`queue_recovery.decide`: requeue, skip or input_lost). `summarizeOptions` and `inputUploadRequired` are persisted on the task row. A task whose uploaded file did not survive a gateway restart fails with `INPUT_LOST_ON_RESTART` instead of running on sample text.

**Evidence:** `src/backend/tests/consensus/test_queue_recovery.py`, including claim, `mark_completed`, enqueue another, claim returns the new task.

**Verification (2026-12-20):**

- `pytest -q tests` from `src/backend`, no database: 1308 passed, 37 skipped (PostgreSQL-gated).
- `pytest -q tests/consensus`: 343 passed, 14 skipped without a database; **357 passed, 0 skipped** against a fresh scratch PostgreSQL 18 (migrations 001-055 plus the dev seed), run twice.
- `ruff check .`, `mypy edgemint` (291 files), `git diff --check`: clean.
- `npm run lint:web`, `npm run test:web` (38 passed), `npm run build:web`: pass.
- `tools/validate_sql.py`: passed. `bash tools/validate_all.sh`: exit 1 only because of pre-existing `verify_vectors.py` routing differences (504); the other validators pass.
- NOT RUN: the 100-task experiment on real phones, Docker restarts, deployment.

### P10-CNS-13 — Pre-experiment hardening

**Status:** done

**Scope:** migration 056 stores uploaded input bytes with SHA-256, workspace id and a 7-day expiry, and stores assignment leases with states queued, dispatched, acknowledged, running, completed, expired, cancelled and failed. Registry restart restores those leases. Stop Experiment treats an owned or uncertain lease as still held. Start is refused with `NO_ELIGIBLE_WORKERS` / "No eligible workers connected" before any grant or task when fewer than three independent eligible owners are polling. The same condition during a run stops it after three ticks. The report separates known-answer cases from open-ended controls and marks unavailable metrics instead of inventing them. Lexical matching is not semantic accuracy.

**Evidence:** `src/backend/tests/consensus/test_restart_lifecycle.py`, `test_restart_recovery_postgres.py` (2 passed on scratch PostgreSQL 18), `test_experiment_runner.py`, `test_queue_recovery.py`, `ConsensusExperimentPage.test.js`. Real-device pilot NOT RUN.

**Verification (2026-12-20, hardening):**

- Isolated baseline `c1dd08e` (`git archive`): `tools/verify_vectors.py` with backend modules importable reports 504 errors; the current tree reports the same 504. Routing was not changed.
- Fresh scratch PostgreSQL 18, migrations plus `database/seed/dev_mock_data.sql`: baseline `tests/dev` + `tests/operations` 14 failed / 259 passed; current tree 12 failed / 274 passed. The 9 remaining `tests/dev` failures and 3 `tests/operations` FIBON admin failures also fail on the baseline. The two baseline `test_portal_api.py` API-key waits failed on baseline and passed on the current tree in this run; they remain a known pre-existing timeout risk.
- `pytest -q tests` from `src/backend`, no database: 1321 passed, 39 skipped.
- `pytest -q tests/consensus tests/operations/test_consensus_experiment_api.py` against scratch PostgreSQL 18 with migrations 001-056: 385 passed, 0 skipped.
- Migration 056 applied twice: idempotent. `tools/validate_sql.py`: passed (57 migrations).
- `ruff check .`, `mypy edgemint` (293 files), `git diff --check`: clean.
- `npm run lint:web`, `npm run test:web` (39 passed), `npm run build:web`: pass.
- `bash tools/validate_all.sh`: **FAIL — CONFIRMED PRE-EXISTING** (`verify_vectors.py` 504). Traceability SQL table count regenerated to 133.
- Real-device verification: BLOCKED — no connected devices. Production readiness: NOT APPROVED.

**Continuation verification (2026-12-20):**

- Isolated baseline `tests/dev` with a fresh scratch database: **11 failed**, 193 passed. Current tree: **9 failed**, 195 passed. The 9 shared failures are confirmed pre-existing. The two `test_portal_api.py` API-key waits failed on baseline and passed on the current tree in this run.
- Start now creates the active run before granting test FIBON. A failed grant leaves no active session.
- `pytest -q tests` no database: 1325 passed, 39 skipped.
- Consensus Postgres suite: 389 passed, 0 skipped.
- Routing validation: **FAIL — CONFIRMED PRE-EXISTING**.
- Real-device verification: BLOCKED — no connected devices.

### P10-CNS-14 — Final software acceptance audit

**Status:** done

**Evidence:** report section 18. Focused reliability tests 182 passed without a database. Consensus plus experiment operations API on a fresh scratch PostgreSQL 18: 389 passed, 0 skipped. Migration 056 reapplied with `IF NOT EXISTS` notices only. Real-device verification remains BLOCKED.

