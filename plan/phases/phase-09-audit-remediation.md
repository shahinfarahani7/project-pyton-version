# Phase 9 — Audit Remediation (F01–F19)

> **Authority:** [docs/EdgeMint-Repository-Audit-47608d5.md](../../docs/EdgeMint-Repository-Audit-47608d5.md)
> **Last updated:** 2026-11-29

## Summary

| Task | Status | Evidence |
|------|--------|----------|
| P9-AUDIT-01 Baseline | done | `plan/evidence/audit-remediation-p9-phase1.json` |
| P9-AUDIT-02 Safety/Lease | done | `plan/evidence/audit-remediation-p9-phase2.json` |
| P9-AUDIT-03 Acceptance | done | `database/sql/038_acceptance_terminal_guard.sql`, tests |
| P9-AUDIT-04 Durable recovery | done | `src/apps/worker/lib/runtime/encrypted_store.dart` |
| P9-AUDIT-05 Control plane | done | `src/backend/edgemint/routing/scheduler_consumer.py` |
| P9-AUDIT-06 Tests/catalog | done | updated backend tests, verifier |
| P9-AUDIT-07 Final gates | done | `plan/evidence/audit-remediation-p9-phase7.json` (source complete; runtime NOT_RUN) |
| P9-AUDIT-08 Admin access fixes | done | `database/sql/047_operations_admin_handoff_redemptions.sql`, operations tests (IMPLEMENTED_DEV_ONLY) |
| P9-AUDIT-09 Worker app events | done | `database/sql/048_worker_app_events.sql`, worker/backend/portal tests (IMPLEMENTED_DEV_ONLY) |

### P9-AUDIT-01 — Baseline (F04,F05,F06,F07,F02,F16)

**Status:** done

**Scope:** Token provider, manifest/output routes, portal multipart, model fetch scripts, cold-start load, single model owner.

**Evidence:** `plan/evidence/audit-remediation-p9-phase1.json`

### P9-AUDIT-02 — Device safety and lease (F03,F08)

**Status:** done

**Evidence:** `plan/evidence/audit-remediation-p9-phase2.json`

### P9-AUDIT-03 — Acceptance integrity (F01,F15)

**Status:** done

**Evidence:** `database/sql/038_acceptance_terminal_guard.sql`, `src/backend/edgemint/results/validator.py`

### P9-AUDIT-04 — Durable recovery (F09,F17,F12,F13)

**Status:** done

**Evidence:** `database/sql/039_atomic_reservation_recheck.sql`, `database/sql/040_task_run_fence_budget.sql`

### P9-AUDIT-05 — Control plane (F10,F11)

**Status:** done

**Evidence:** `src/backend/edgemint/routing/scheduler_consumer.py`, bootstrap grant fields

### P9-AUDIT-06 — Tests and catalog hygiene (F14,F18,F19)

**Status:** done

**Evidence:** backend test updates, `tools/verify_production_auto_assignment_source.py`

### P9-AUDIT-07 — Production gates (closure)

**Status:** done

**Evidence:** `plan/evidence/audit-remediation-p9-phase7.json` — implementation complete; Flutter E2E / physical / 20-worker marked NOT_RUN pending hardware environment

### P9-AUDIT-08 — Operations admin access review fixes (commits 5657afb, 5986571)

**Status:** done

**Classification:** IMPLEMENTED_DEV_ONLY — deterministic tests pass; SQL 047 was not executed against PostgreSQL (no database in the verification environment).

**Scope:** Block granting, downgrading or removing an admin whose role exceeds the operator's own; audit `admin.grant:*` / `admin.revoke`; sessions minted for an admin email (`adm` claim) are rejected with `ADMIN_ACCESS_REVOKED` once that email is removed or re-roled; handoff codes are single-use (`jti` recorded in `operations_admin_handoff_redemptions`) and stripped from the address bar; runtime `CREATE TABLE` removed from `portal_admin.py` (migration 046 is the only schema source); a failed admin handoff no longer undoes the customer sign-in and the admin login page explains `DEV_LOGIN_DISABLED`.

**Evidence:**
- SQL: `database/sql/047_operations_admin_handoff_redemptions.sql`
- Source: `src/backend/edgemint/operations/auth.py`, `src/backend/edgemint/operations/admin_handoff.py`, `src/backend/edgemint/services/operations.py`, `src/apps/operations-portal/src/pages/LoginPage.vue`, `src/apps/customer-portal/src/auth/session.js`
- Tests: `src/backend/tests/operations/test_portal_admin_emails.py`, `src/backend/tests/operations/test_admin_handoff.py`, `src/apps/operations-portal/src/App.test.js`, `src/apps/customer-portal/src/App.test.js`
- Commands (2026-11-29, Python 3.13.18 from `uv.lock`): `PYTHONPATH=src/backend python -m pytest -q src/backend/tests/operations` → 58 passed

**Known gap:** production (non-development) environments still have no admin sign-in path: `session:sso` returns `SSO_NOT_CONFIGURED`, and portal/handoff login are development-only. This predates these commits.

### P9-AUDIT-09 — Worker app diagnostic events and operations Logs page

**Status:** done

**Classification:** IMPLEMENTED_DEV_ONLY — deterministic tests pass; no live phone upload, no PostgreSQL execution of the list/summary SQL.

**Scope:** Phone records metadata-only events (structured events, errors, crashes via `FlutterError.onError` / `PlatformDispatcher.onError` / `runZonedGuarded`) into a persisted queue (2000 events / 1 MB cap) and uploads batches of ≤200 to `POST /workers/{workerId}/logs:batch` only while the radio is online and a worker session exists; failed batches back off (30 s doubling to 15 min). `WorkerPipelineLog.info` stays on-device because existing info lines carry prompt/response previews. Model lifecycle events: admission, download started/resumed/progress/retry/paused/completed/failed, verify passed/failed, activate started/succeeded/failed, load, ready, unload, inference completed/failed. Server applies its own attribute allowlist and redaction, deduplicates by `clientEventId`, and purges rows older than 30 days hourly. Operations portal: `/worker-logs` page with filters, event detail, grouped recent errors and an install-to-ready funnel; per-device link from Workers.

**Evidence:**
- SQL: `database/sql/048_worker_app_events.sql`
- Contracts: `contracts/openapi/edgemint-worker-api.yaml` (`uploadWorkerAppEvents`), `dsl/operation-contracts/uploadWorkerAppEvents.yaml`, `samples/by-operation/uploadWorkerAppEvents.json`, `cursor/execution-units.json` (OP-142); no CloudEvent (ingestion, not a domain event)
- Source: `src/backend/edgemint/workers/app_events.py`, `src/apps/worker/lib/runtime/worker_event_recorder.dart`, `src/apps/worker/lib/runtime/worker_model_events.dart`, `src/apps/worker/lib/runtime/worker_crash_reporter.dart`, `src/apps/operations-portal/src/pages/WorkerLogsPage.vue`
- Tests: `src/backend/tests/workers/test_worker_app_events.py`, `src/backend/tests/operations/test_worker_logs_api.py`, `src/apps/worker/test/runtime/worker_event_recorder_test.dart`, `src/apps/worker/test/runtime/worker_model_lifecycle_events_test.dart`, `src/apps/operations-portal/src/pages/WorkerLogsPage.test.js`
- Commands (2026-11-29): backend full suite 815 passed / 15 failed (all 15 fail identically on HEAD 5986571); `flutter test` 768 passed / 3 failed (all 3 fail identically on HEAD); operations-portal vitest 23 passed, customer-portal vitest 46 passed and both builds pass (Node 24.22.3, fresh install in a scratch copy because `package-lock.json` pins non-existent `tinyrainbow@4.0.0`); `python tools/validate_single_operation.py uploadWorkerAppEvents` passed; `tools/validate_all.sh` fails at `validate_dsl` with errors identical to the pre-change baseline.

**Not covered by deterministic tests:** native model activation events (need the FlutterGemma platform), live upload from a phone, list/summary SQL against PostgreSQL.
