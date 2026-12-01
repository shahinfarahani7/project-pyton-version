# Worker app diagnostics (event logs)

> **Status:** IMPLEMENTED_DEV_ONLY (P9-AUDIT-09). Deterministic worker, backend and portal tests exist; no live phone upload and no PostgreSQL run of the list/summary SQL is recorded.
> **Owner files:** worker `src/apps/worker/lib/runtime/worker_event_recorder.dart`, `worker_model_events.dart`, `worker_crash_reporter.dart`, `worker_pipeline_log.dart`, `lib/main.dart` (error hooks); backend `src/backend/edgemint/workers/app_events.py`, `services/worker_registry.py` (`POST /workers/{worker_id}/logs:batch`), `services/operations.py` (`/internal/operations/worker-logs*`); operations portal `src/pages/WorkerLogsPage.vue`.

## What it does

The phone records metadata-only diagnostic events and uploads them in batches so operators can see install, model and crash problems without a USB cable.

## Phone side

- Sources: structured events, errors and crashes from `FlutterError.onError`, `PlatformDispatcher.onError` and `runZonedGuarded`.
- Persisted queue capped at 2 000 events / 1 MB. Batches of ≤ 200 events.
- Uploads only while the radio is online **and** a worker session exists (see the offline rule in [.cursor/rules/worker-task-delivery.mdc](../../.cursor/rules/worker-task-delivery.mdc)). Failed batches back off from 30 s, doubling to 15 min.
- `WorkerPipelineLog.info` lines stay on the device because they include prompt/response previews.
- Model lifecycle events: admission; download started / resumed / progress / retry / paused / completed / failed; verify passed / failed; activate started / succeeded / failed; load; ready; unload; inference completed / failed.

## Server side

- `POST /workers/{workerId}/logs:batch` (OP-142, `dsl/operation-contracts/uploadWorkerAppEvents.yaml`, `contracts/openapi/edgemint-worker-api.yaml`, sample `samples/by-operation/uploadWorkerAppEvents.json`). Permission `worker.health:write`; a token for another worker is rejected. Returns `202`.
- Deduplicated per device by `clientEventId`. Server-side attribute allowlist and redaction of secrets and emails, independent of the phone filter. Limits: message 2 000 chars, stack 16 000 chars, attribute value 256 chars.
- Table `worker_app_events` (migration 048). Rows older than 30 days are purged hourly in batches of 5 000.
- Operations: `GET /internal/operations/worker-logs` (filters, event detail) and `GET /internal/operations/worker-logs/summary` (grouped recent errors, install-to-ready funnel). The Workers page links to each device's logs.

## Invariants

- Never upload task content, prompts, model output, credentials or emails. The server allowlist must stay even if the phone filter is correct.
- No upload, HTTP or background work while the phone radio is offline.
- Logging must never block or fail task execution.

## Tests

Worker: `test/runtime/worker_event_recorder_test.dart`, `test/runtime/worker_model_lifecycle_events_test.dart`. Backend: `src/backend/tests/workers/test_worker_app_events.py`, `src/backend/tests/operations/test_worker_logs_api.py`. Operations portal: `src/pages/WorkerLogsPage.test.js`, `src/pages/WorkersPage.test.js`.

## Known gaps

Native model activation events need the FlutterGemma platform and are not covered by deterministic tests. Live upload from a phone and the PostgreSQL list/summary queries are NOT RUN.

## Sync log

| Date | Commit | Change | Checks |
| --- | --- | --- | --- |
| 2026-12-01 | `9b2de0a` | Page created from P9-AUDIT-09 and code | Backend `test_worker_app_events.py` and `src/backend/tests/operations/test_worker_logs_api.py` passed (Python 3.13.18, cwd `src/backend`). Worker and operations-portal tests NOT RUN in this sync. |
