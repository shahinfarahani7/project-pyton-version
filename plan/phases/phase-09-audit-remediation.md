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
| P9-AUDIT-10 Separate app/portal accounts | done | `database/sql/049_account_audience.sql`, `database/sql/050_worker_device_account_link.sql`, tests (IMPLEMENTED_DEV_ONLY) |
| P9-AUDIT-11 Portal FIBON credit, Stripe, settings | done | `database/sql/051_fibon_wallets.sql`, `src/backend/tests/billing/test_fibon_postgres.py` (IMPLEMENTED_DEV_ONLY) |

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

### P9-AUDIT-10 — Separate app and portal accounts

**Status:** done

**Classification:** IMPLEMENTED_DEV_ONLY — deterministic tests pass and the SQL ran on PostgreSQL 18; no live phone has linked an account yet.

**Scope:** Each local email account has one audience: `app` (sign-up with `X-Edgemint-Client: worker`) or `portal` (any other caller). Signing in to the other client returns `ACCOUNT_AUDIENCE_MISMATCH`. Browser sessions record the audience; the customer portal, operations `session:portal` and the portal-admin email lookup reject app sessions. The 3 accounts that existed before migration 049 are backfilled as `app`. Phones link to the signed-in app account through `POST /v1/worker/account-link` (worker bearer token + email session cookie) and show the account balance (task earnings of all linked phones + admin grants), falling back to the device balance.

**Evidence:**
- SQL: `database/sql/049_account_audience.sql`, `database/sql/050_worker_device_account_link.sql`
- Contracts: `contracts/openapi/edgemint-worker-api.yaml` (`linkWorkerAccount`), `dsl/operation-contracts/linkWorkerAccount.yaml`, `samples/by-operation/linkWorkerAccount.json`, `cursor/execution-units.json` (OP-143), `dsl/catalog/errors/error-catalog-v2.yaml` (`ACCOUNT_AUDIENCE_MISMATCH`, `APP_SESSION_REQUIRED`)
- Source: `src/backend/edgemint/security/account_audience.py`, `src/backend/edgemint/dev/email_otp.py`, `src/backend/edgemint/services/api_gateway.py`, `src/backend/edgemint/services/worker_registry.py`, `src/backend/edgemint/billing/app_fibon.py`, `src/apps/worker/lib/api/worker_account_link_client.dart`
- Tests: `src/backend/tests/dev/test_account_audience.py`, `src/backend/tests/dev/test_email_otp.py`, `src/backend/tests/workers/test_worker_account_link.py`, `src/backend/tests/operations/test_operations_portal_login.py`, `src/apps/worker/test/api/worker_account_link_client_test.dart`, `src/apps/worker/test/runtime/worker_fibonai_earnings_test.dart`

### P9-AUDIT-11 — Portal FIBON credit, Stripe top-ups, admin grants and Settings

**Status:** done

**Classification:** IMPLEMENTED_DEV_ONLY — deterministic tests pass; the SQL store, settings and admin queries passed against PostgreSQL 18; no live Stripe payment (keys and price are entered by an admin after deploy).

**Scope:** Portal FIBON moves from api-gateway memory to Postgres: a `free_monthly` wallet (Settings → monthly free FIBON, default 1,500; unused balance expires at month end) and a `paid` wallet (Stripe purchases and admin grants; never expires). Tasks draw free first; a released hold from a closed month expires its free part. The 1,000,000 FIBON sign-up grant, `POST /v1/workspaces/{id}/wallets` and the Add wallet UI are removed. Stripe Checkout in USD credits `amount_micro_usd * 10000 // price` once per session after the signature is verified. Operations portal adds Portal credit, App FIBON and Settings pages (price, monthly free, Stripe on/off, min/max purchase, Fernet-encrypted Stripe keys shown as last 4 only, task price, app reward ≤ price, max grant). Price changes apply only to new tasks and purchases.

**Evidence:**
- SQL: `database/sql/051_fibon_wallets.sql`
- Source: `src/backend/edgemint/billing/customer_fibon_store.py`, `src/backend/edgemint/billing/fibon_wallet_rules.py`, `src/backend/edgemint/billing/platform_settings.py`, `src/backend/edgemint/billing/stripe_checkout.py`, `src/backend/edgemint/operations/fibon_admin.py`, `src/backend/edgemint/services/operations.py`, `src/apps/operations-portal/src/pages/PortalCreditPage.vue`, `src/apps/operations-portal/src/pages/AppFibonPage.vue`, `src/apps/operations-portal/src/pages/SettingsPage.vue`, `src/apps/customer-portal/src/pages/BillingPage.vue`
- Tests: `src/backend/tests/billing/test_fibon_postgres.py`, `src/backend/tests/dev/test_customer_fibon_store.py`, `src/backend/tests/billing/test_platform_settings.py`, `src/backend/tests/billing/test_stripe_checkout.py`, `src/backend/tests/operations/test_fibon_admin_endpoints.py`, `src/backend/tests/dev/test_fixtures.py`, `src/backend/tests/dev/test_fibonai_task_settlement.py`, `src/apps/operations-portal/src/pages/FibonAdminPages.test.js`, `src/apps/customer-portal/src/pages/BillingPage.test.js`
- Commands (2026-11-29): backend full suite 868 passed / 15 failed / 23 skipped (all 15 failures are in the pre-change baseline list); migrations 001–051 plus `database/seed/dev_mock_data.sql` applied to a scratch PostgreSQL 18 database, then `test_fibon_postgres.py`, `test_portal_api.py`, `test_api_gateway_auth.py`, `test_worker_account_link.py`, `test_email_otp.py` → 39 passed; migrations 049–051 dry-run (`BEGIN … ROLLBACK`) on the production schema succeeded; operations-portal vitest 30 passed, customer-portal vitest 46 passed, both builds pass; worker `flutter test` 774 passed / 3 failed (pre-existing: summarize progress events, summarize key-point trim, sign-out widget test which also fails with the HEAD controller); `tools/validate_all.sh` scripts: 11 fail with error lines identical to the pre-change baseline (12 failed before).

**Known gaps:** the dev-BFF routes `POST /v1/workspaces/{id}/fibon-purchases` and `POST /v1/payments/stripe/webhook` have no OpenAPI entry (the normative public API is micro-EUR; the removed wallets route had none either). `test_dev_api_key_submits_task_without_browser_session` passes on a fresh database but fails when the same database is reused (API-key path, not touched here; HEAD comparison BLOCKED because the scratch HEAD copy lacks `dsl/`).
