# Phase 9 — Audit Remediation (F01–F19)

> **Authority:** [docs/archive/fa/EdgeMint-Repository-Audit-47608d5.md](../../docs/archive/fa/EdgeMint-Repository-Audit-47608d5.md)
> **Last updated:** 2026-12-05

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
| P9-AUDIT-12 Email-verified sign-up | done | `src/backend/tests/dev/test_email_otp.py`, `docs/modules/auth-and-accounts.md` (IMPLEMENTED_DEV_ONLY) |
| P9-AUDIT-13 Background removal withdrawn | done | `src/backend/tests/tasks/test_catalog_closure.py`, worker route regression test (IMPLEMENTED_DEV_ONLY) |
| P9-AUDIT-14 Portals on own domains | done | nginx configs, `docs/modules/portals-and-domains.md` (IMPLEMENTED_DEV_ONLY; no automated test) |
| P9-PKG-A Model package manifest | done | `src/apps/worker/test/models/model_package_manifest_test.dart` (IMPLEMENTED_DEV_ONLY; no runtime caller) |
| P9-PKG-B Manifest authentication | done | `src/apps/worker/test/runtime/model_package_signature_test.dart` (IMPLEMENTED_DEV_ONLY; no production key) |
| P9-PKG-C Chunk downloader | done | `src/apps/worker/test/runtime/resumable_package_chunk_test.dart` (IMPLEMENTED_DEV_ONLY) |
| P9-PKG-D Native zstd decoder | done | `src/apps/worker/android/app/src/test/kotlin/io/edgemint/edgemint_worker/ZstdChunkDecoderTest.kt` (IMPLEMENTED_DEV_ONLY; no device run) |
| P9-PKG-E Checkpoint and recovery | done | `src/apps/worker/test/runtime/model_package_installer_test.dart` (IMPLEMENTED_DEV_ONLY) |
| P9-PKG-F Installer and activation | done | `src/apps/worker/test/runtime/model_package_controller_test.dart` (IMPLEMENTED_DEV_ONLY) |
| P9-PKG-G Progress UI | done | `src/apps/worker/test/ui/model_package_progress_card_test.dart` (IMPLEMENTED_DEV_ONLY) |
| P9-PKG-H Device acceptance | blocked | no device connected; `docs/modules/model-package-delivery.md` runbook |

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

### P9-AUDIT-12 — Email-verified 3-step sign-up, SMTP delivery, opt-in dev code (commits 08a6125, 8d4bb96)

**Status:** done

**Classification:** IMPLEMENTED_DEV_ONLY — deterministic tests pass; no real SMTP delivery was exercised; routes answer only in `development`/`test`.

**Scope:** Sign-up is `POST /auth/email-signup` `{email}` (emails a 6-digit code, 5 min) → `POST /auth/email-signup/verify` `{challengeId, email, code}` (returns a single-use `signupToken`, 15 min) → `POST /auth/email-signup/complete` `{email, signupToken, password}` (creates the account and session). No account or password exists before step 3. SMTP comes from `EDGEMINT_OTP_SMTP_HOST/PORT/SECURITY/USERNAME/PASSWORD/FROM` (`none`/`starttls`/`ssl`; login requires TLS); an invalid configuration is logged and the request returns `emailDispatched=false`. `devCode` is returned only when `EDGEMINT_OTP_EXPOSE_DEV_CODE=true` in `development`/`test`; settings reject it in `staging`/`production`. Customer portal `LoginPage.vue` and worker `WorkerEmailAuthClient` use the 3-step flow.

**Evidence:**
- Source: `src/backend/edgemint/dev/email_otp.py`, `src/backend/edgemint/services/api_gateway.py`, `src/backend/edgemint/building_blocks/settings.py`, `compose.backend.yaml`, `tools/generate_compose_backend.py`, `.env.docker.example`, `src/apps/customer-portal/src/pages/LoginPage.vue`, `src/apps/worker/lib/api/worker_email_auth_client.dart`, `src/apps/worker/lib/ui/worker_login_screen.dart`
- Docs: `docs/modules/auth-and-accounts.md`
- Tests: `src/backend/tests/dev/test_email_otp.py`, `src/apps/worker/test/ui/worker_email_login_test.dart`, `src/apps/customer-portal/src/App.test.js`
- Commands (2026-12-01, Python 3.13.18 from `src/backend/uv.lock` plus `jsonschema==4.26.0`, run from `src/backend` so the developer `.env` database URL is not loaded): `PYTHONPATH=. python -m pytest -q tests/dev/test_email_otp.py tests/dev/test_account_audience.py tests/security/test_api_gateway_auth.py tests/operations tests/workers/test_worker_account_link.py tests/workers/test_worker_app_events.py tests/billing tests/dev/test_customer_fibon_store.py tests/tasks/test_catalog_closure.py` → 181 passed, 6 skipped (PostgreSQL not available), 1 failed (`test_catalog_sync_has_56_entries_with_complete_metadata`, pre-existing: catalog has 59 types). Worker (Flutter 3.44.0) `flutter test test/ui/worker_email_login_test.dart test/api/worker_account_link_client_test.dart` → 15 passed, 1 failed (`signed-in profile can sign out`, pre-existing per P9-AUDIT-11). Customer portal (Node 24.21.0, fresh install in a scratch copy because `package-lock.json` pins non-existent `tinyrainbow@4.0.0`) `vitest run` → 49 passed; `vite build` passed.

**Known gaps:** no OpenAPI/DSL contract for `/auth/email-*` (`docs/modules/CONFLICTS.md` C-04); OTP challenges, sign-up grants and password lockout are process memory (C-02); one fixed password salt (C-03); the public deployment runs with `EDGEMINT_ENVIRONMENT=development` (C-01).

### P9-AUDIT-13 — Background removal withdrawn end to end

**Status:** done

**Classification:** IMPLEMENTED_DEV_ONLY — deterministic tests pass; rejection through the live portal or API was not exercised.

**Scope:** Commit `17ee4d7` stopped registering `RemoveBackgroundHandler` (the APK has no segmentation runtime), but the catalog still marked `image.remove_background` executable, so tasks were admitted and waited for a phone that could never claim them. The catalog (`src/shared/task-types/catalog.json`) and retry matrix (`dsl/policies/retry/task-retry-matrix-v1.yaml`) now mark it `executable: false` / `retryClass: no_retry`; `tools/generate_retry_policy_matrix.py` classifies it the same way. `validate_queue_admission` rejects it with `422 TASK_TYPE_NOT_EXECUTABLE`, the retry policy resolves `NO_RETRY`, and the customer-portal type picker hides non-executable types. The worker route test now requires every executable catalog ID to have a handler registered in the APK. Mapper, resource envelope, golden fixture and validator are unchanged for re-enabling later.

**Evidence:**
- Source: `src/shared/task-types/catalog.json`, `dsl/policies/retry/task-retry-matrix-v1.yaml`, `tools/generate_retry_policy_matrix.py`, `src/apps/customer-portal/src/config/taskTypeCatalog.js`, `src/apps/worker/lib/tasks/mobile_task_dispatcher.dart` (`17ee4d7`)
- Tests: `src/backend/tests/tasks/test_catalog_closure.py` (`test_task_type_without_worker_runtime_is_rejected_at_admission`, control `test_executable_image_task_still_admitted`), `src/apps/worker/test/tasks/task_type_route_regression_test.dart`, `src/apps/customer-portal/src/config/taskTypeCatalog.test.js`
- Commands (2026-12-01): each new test fails against the HEAD catalog and passes after the change (backend: `assert True is False` on HEAD; worker: `catalog executable IDs that no handler in this APK can run: [image.remove_background]` on HEAD; portal: 1 failed on HEAD). Backend catalog/routing/vision tests: 6 failures identical to HEAD (all from the 56 vs 59 catalog count). Worker `flutter analyze`: no errors, nothing in changed files; `flutter test test/tasks test/runtime/execution_plan_runner_test.dart test/runtime/model_runtime_manager_test.dart test/runtime/worker_session_lifecycle_test.dart test/runtime/assignment_coordinator_test.dart test/runtime/checkpoint_manager_test.dart` → 96 passed, 1 failed (`emits monotonic progress events for multi-stage summarize plan`, pre-existing per P9-AUDIT-11). `tools/validate_dsl.py` and `tools/validate_catalog_closure.py`: same error set as HEAD.

**Known gaps:** `tools/generate_retry_policy_matrix.py` cannot be run: its inventory (`plan/evidence/phase-00-catalog-inventory.json`) has 56 types and the catalog has 59 (`KeyError: 'document.classify'`), so the two generated files were edited by hand to match the generator rule.

### P9-AUDIT-14 — Portals on their own domains (commit 92f0c50)

**Status:** done

**Classification:** IMPLEMENTED_DEV_ONLY — configuration only; no automated test exists and the live domains were not checked in this session.

**Scope:** Marketing site links to `https://app.fibonai.app` instead of a raw IP; customer-portal and operations-portal nginx resolve backend containers per request (`resolver 127.0.0.11`); the operations portal proxies `/auth/` to api-gateway so admin sign-in stays same-origin under its CSP.

**Evidence:**
- Source: `src/apps/customer-portal/nginx.conf`, `src/apps/operations-portal/nginx.conf`, `src/apps/marketing-site/src/config/env.js`, `src/apps/marketing-site/.env.example`
- Docs: `docs/modules/portals-and-domains.md`
- Tests: none (gap)

### P9-PKG-A — Signed chunked ZSTD model package: baseline and manifest

**Status:** done

**Classification:** IMPLEMENTED_DEV_ONLY — deterministic tests pass; nothing calls the parser yet (the package path is wired in P9-PKG-F behind a flag that is off by default).

**Scope:** Deliver the same Gemma 4 E4B model (`gemma-4-E4B-it.litertlm`, 3,659,530,240 bytes, SHA-256 `0b2a8980…52e0`) as 55 independent zstd frames from a static HTTPS origin. This task parses and validates the schema 1 package manifest and binds it to `WorkerModelCatalog`. Strict schema (unknown or missing fields rejected), canonical numeric `packageVersion`, zstd only with `windowLog <= 24`, contiguous chunk indices and offsets, chunk file names derived from the index, size sums, 64-bit bounds and a 512 KiB manifest cap. `level` is informational and not enforced. The manifest's model ID, variant `full`, file name, size and SHA-256 must equal the catalog's general model; a higher package version cannot authorize different weights.

**Baseline:** branch `feature/model-package-zstd` from `master` `b0a48ac` (2026-12-02). `gemma` (`d332c1e`) is a strict ancestor 71 commits behind and lacks `ResumableModelDownload`, so it is not the baseline (`docs/modules/CONFLICTS.md` C-14). `git ls-remote origin` matched the local remote-tracking refs.

**Evidence:**
- Source: `src/apps/worker/lib/models/model_package_manifest.dart`
- Tests: `src/apps/worker/test/models/model_package_manifest_test.dart` (MDL-001, MDL-005 to MDL-009, identity binding)
- Fixture: `src/apps/worker/test/fixtures/model_package/gemma-4-e4b-it-v1.manifest.json`, a byte-exact copy of the research package manifest (19,690 bytes, SHA-256 `bd92fdde05b2972ea63a1e944ea5e68f6d515c09666e48cb23872c32e1e7c879`, asserted by the test)
- Commands (2026-12-05, Flutter in `src/apps/worker`): baseline before the change `flutter test` → 778 passed, 3 failed (pre-existing: summarize progress events, summarize key-point trim, sign-out widget test); `flutter analyze` → 0 errors, 80 warnings, 46 infos. After the change `flutter test test/models/model_package_manifest_test.dart` → 17 passed; `flutter analyze` on the new files → no issues. `tools/validate_all.sh` scripts run one by one: 11 fail, the same set as before the change, and none mention the new files.

**Correction (2026-12-05, review of P9-PKG-A):** `jsonDecode` collapsed duplicate member names, so the manifest now goes through a private strict RFC 8259 parser in the same file. It rejects duplicate names at every level (compared after escape decoding, so `"\u006dodelId"` collides with `"modelId"`, and identical values are no exception), a leading byte order mark, nesting deeper than 16, number literals longer than 32 characters and integers outside 64 bits. The practical size ceiling was lowered from 64 GiB to 16 GiB. The manifest test file now has 26 tests.

**Known gaps:** running `tools/regenerate_package_metadata.py` deletes tracked `src/apps/*/dist` files and rewrites checksum files (`docs/modules/CONFLICTS.md` C-21); those side effects were reverted and are not part of this task.

### P9-PKG-B — Model package: manifest authentication, trust configuration, anti-rollback policy

**Status:** done

**Classification:** IMPLEMENTED_DEV_ONLY — deterministic tests pass; no production signing key or package URL exists, so an enabled build fails with `PACKAGE_TRUST_MISSING`; the version state is a tested policy, not yet stored durably.

**Scope:** `ModelPackageAuthenticator.authenticate` checks in this order: manifest size (512 KiB), signature exactly 64 bytes, a non-empty trust list, pure Ed25519 (RFC 8032) over the exact manifest bytes under any trusted key, then strict parse, catalog identity and version policy. Verification uses `DartEd25519(sha512: DartSha512())` from `cryptography` 2.9.0 (exact pin) so no plugin or global override can swap it; any library error counts as a failed verification. `ModelPackageTrust` accepts 1 to 3 raw 32-byte keys in lowercase hex. `ModelPackageConfig` is off unless `WORKER_MODEL_PACKAGE_ENABLED=true`; when on it needs an https `WORKER_MODEL_PACKAGE_BASE_URL` without credentials, query or fragment, and uses only the compiled `productionTrustedKeys` list, which is empty and has no build-time or runtime override. `ModelPackageVersionState` rejects versions below the compiled minimum (1) or the highest activated version, and an activated version with a different manifest SHA-256; only `recordActivation` advances it, so fetching, authenticating or a failed install never does. Failure kinds: configuration, transport, cancelled, security, integrity, storage, activation, each with a specific code.

**Dependency review (`cryptography` 2.9.0):** publisher `dint.dev`, Apache-2.0, archive SHA-256 `3eda3029d34ec9095a27a198ac9785630fe525c0eb6a49f3d575272f8e792ef0` (matches pub.dev and `pubspec.lock`); resolution adds only this package. OSV, GitHub advisories and pub.dev advisories list nothing. Upstream issue dint-dev/cryptography#224 and the reports it links (emz-hanauer/dart-cryptography #12 AES-GCM counter overflow, #13 and #14 AES-CBC/CTR with HMAC not covering the IV) and #214 (`decryptStream` MAC check) concern encryption only, which this app does not use. `DartEd25519.verify` rejects non-canonical point encodings (y ≥ p) and S ≥ L and verifies cofactorless; it accepts small-order and mixed-order public keys, which Wycheproof marks "acceptable" and which matters only for keys an attacker chooses, not for our trusted keys.

**Evidence:**
- Source: `src/apps/worker/lib/runtime/model_package_signature.dart`, `src/apps/worker/lib/runtime/model_package_state.dart`, `src/apps/worker/lib/config/model_package_config.dart`, `src/apps/worker/lib/models/model_package_manifest.dart`, `src/apps/worker/pubspec.yaml`, `src/apps/worker/pubspec.lock`
- Fixtures: `src/apps/worker/test/fixtures/model_package/signed/` made by `src/apps/worker/test/fixtures/model_package/generate_signed_fixtures.sh` with OpenSSL 3.0.13 and throwaway keys (private keys deleted; every signature also verified by OpenSSL); `src/apps/worker/test/fixtures/model_package/vectors/rfc8032_ed25519.json` (RFC 8032 section 7.1, the 5 pure Ed25519 vectors; 4 cross-checked with OpenSSL, TEST 1 has an empty message the OpenSSL 3.0 CLI cannot process); `src/apps/worker/test/fixtures/model_package/vectors/wycheproof_ed25519_test.json` (C2SP/wycheproof `testvectors_v1/ed25519_test.json` at `a3d5d1423f2592d6646836a45a21a1b209da9f4d`, SHA-256 `ea80ffebac085e21cb9d3e903e7fa2b448d96702da5b31f061d0b83b430b74b3`)
- Tests: `src/apps/worker/test/runtime/model_package_signature_test.dart` (25), `src/apps/worker/test/runtime/model_package_state_test.dart` (9), `src/apps/worker/test/config/model_package_config_test.dart` (6), `src/apps/worker/test/models/model_package_manifest_test.dart` (26)
- Commands (2026-12-05, Flutter 3.44.0 / Dart 3.12.0 in `src/apps/worker`): the four files → 66 passed. Wycheproof: 117 valid all verify, 64 invalid all rejected, 29 acceptable all accepted. Full `flutter test` → 844 passed, 3 failed (the same pre-existing three as P9-PKG-A). `flutter analyze` → 0 errors, 80 warnings, 46 infos (unchanged). `tools/validate_all.sh` scripts run one by one in an isolated copy of the working tree (`git ls-files -co --exclude-standard`): the same 11 fail as before; `tools/verify_vectors.py` timed out in the copy (it needs about 335 s) and was rerun in the checkout, where it is read-only and its errors match the baseline.

**Known gaps:** the version state is not yet persisted; its durable location (outside temporary package directories) and the activation transaction belong to P9-PKG-E/F, as does the policy for an unreadable state file. The verifier runs in pure Dart on the host VM in these tests; the same code on the phone is not yet exercised. Production deployment is BLOCKED until a production public key and package URL are supplied. (Closed in P9-PKG-E/F: durable state store, pre-activation version binding, unreadable-state policy.)

### P9-PKG-C — Model package: chunk transfer policy

**Status:** done

**Classification:** IMPLEMENTED_DEV_ONLY — loopback HTTP tests; https requirement and certificate validation tested separately.

**Scope:** `ResumableTransferPolicy.packageChunk` (opt-in; `legacy` is the default and keeps every message, event and behaviour): https only, redirects refused, 200 to a Range request restarts the chunk, 416 discards saved bytes and restarts, `If-Range` with a stored strong ETag (weak ETags ignored, a changed ETag restarts), exponential backoff capped at 60 s, incremental SHA-256 with a single re-hash of a resumed prefix, invalid chunks deleted instead of quarantined, byte progress, typed `ModelPackageException` failures.

**Evidence:**
- Source: `src/apps/worker/lib/runtime/resumable_model_download.dart`
- Tests: `src/apps/worker/test/runtime/resumable_package_chunk_test.dart` (21 passed); `src/apps/worker/test/runtime/resumable_model_download_test.dart` and `src/apps/worker/test/runtime/worker_model_lifecycle_events_test.dart` unchanged and passing (26)

### P9-PKG-D — Model package: native streaming zstd decoder and durable files

**Status:** done

**Classification:** IMPLEMENTED_DEV_ONLY — JVM tests against a host build of the same JNI binding; Android packaging checked; no device execution.

**Scope:** zstd-jni was dropped because every patched release (1.5.7-14 to 1.6.0-1) requires `compileSdk` 37 (project: 36, AGP 9.0.1); decision 2026-12-06 (project owner): vendor the official libzstd 1.6.0 decompressor (`zstd-1.6.0.tar.gz`, SHA-256 `2ba599ae2a257976278e7e71e998433a387bfd18aa7b78678229fd5d84f5e9b8`, equal to the published checksum) with CMake and a JNI shim that bounds-checks all buffer positions. `ZstdChunkDecoder` uses fixed direct buffers (128 KiB in, 1 MiB out), re-applies window log 24 after every reset, requires frame completion with all input consumed, rejects trailing, skippable and extra frames, writes positionally with partial-write handling and never past the expected size, hashes incrementally, detects no progress and checks cancellation every iteration. `ModelPackagePlugin` (channel `io.edgemint/model_package`) runs every call on its own pooled thread and confines paths to app storage. `DurableFiles` provides synced writes, atomic renames with directory sync, truncation and range hashing.

**Evidence:**
- Source: `src/apps/worker/android/app/src/main/cpp/CMakeLists.txt`, `src/apps/worker/android/app/src/main/cpp/edgemint_zstd_jni.c`, `src/apps/worker/android/app/src/main/kotlin/io/edgemint/edgemint_worker/ZstdChunkDecoder.kt`, `src/apps/worker/android/app/src/main/kotlin/io/edgemint/edgemint_worker/NativeZstd.kt`, `src/apps/worker/android/app/src/main/kotlin/io/edgemint/edgemint_worker/DurableFiles.kt`, `src/apps/worker/android/app/src/main/kotlin/io/edgemint/edgemint_worker/ModelPackagePlugin.kt`, `src/apps/worker/lib/platform/model_package_native.dart`
- Tests: `src/apps/worker/android/app/src/test/kotlin/io/edgemint/edgemint_worker/ZstdChunkDecoderTest.kt` (22), `src/apps/worker/android/app/src/test/kotlin/io/edgemint/edgemint_worker/DurableFilesTest.kt` (4), `src/apps/worker/android/app/src/test/kotlin/io/edgemint/edgemint_worker/ReferencePackageReconstructionTest.kt` (1, opt-in)
- Commands (2026-12-06): `EDGEMINT_FULL_PACKAGE=1 ./gradlew :app:compileDebugKotlin :app:testDebugUnitTest --no-daemon` → 32 passed, 0 skipped; the full 55-chunk reference package rebuilt byte-exact on the Linux x86-64 host (decode with sync 6.06 s, compressed hashing 3.06 s, final hash 4.93 s). `flutter build apk --debug` and `flutter build apk --release` passed; in both, `libedgemint_zstd.so` (80 KB, stored) has LOAD alignment 16384, exports only the six JNI functions, and `zipalign -c -P 16 -v 4` succeeds; R8 kept `NativeZstd`, its native methods and the `loadLibrary` initializer.

**Known gaps:** no Android device execution, so decoder memory and speed on ARM64 are not measured. `libonnxruntime.so` is 4 KB aligned (C-23, pre-existing).

### P9-PKG-E — Model package: checkpoint, state store and recovery

**Status:** done

**Classification:** IMPLEMENTED_DEV_ONLY — crash points simulated by the on-disk state they leave; real kills are in the P9-PKG-H runbook.

**Scope:** `ModelPackageCheckpoint` (next chunk, committed offset, bound to the manifest digest) is written durably after each decoded chunk is synced and before the compressed chunk is deleted. Recovery validates identity and bounds, re-hashes the last committed region, truncates uncommitted output and restarts cleanly on an unreadable, foreign or inconsistent checkpoint; partial installs of other versions are removed. `ModelPackageStateStore` keeps anti-rollback state and the activation record in `files/model-package-state/`, outside package directories. Versions bind their first authenticated manifest before downloading (closing the pre-activation gap from P9-PKG-B); an unreadable state file is set aside and the compiled minimum applies.

**Evidence:**
- Source: `src/apps/worker/lib/runtime/model_package_checkpoint.dart`, `src/apps/worker/lib/runtime/model_package_state.dart`, `src/apps/worker/lib/runtime/model_package_installer.dart`
- Tests: `src/apps/worker/test/runtime/model_package_installer_test.dart` (33), `src/apps/worker/test/runtime/model_package_state_test.dart` (11)

### P9-PKG-F — Model package: installer and runtime integration

**Status:** done

**Classification:** IMPLEMENTED_DEV_ONLY — integration through the controller tested with the package flag; FlutterGemma registration and LiteRT-LM load on a device are NOT RUN.

**Scope:** `WorkerModelInstaller.installFromPackage` reuses `ArtifactInstallCoordinator`, the `model.download` foreground service and the existing activation path (moved unchanged into `_activateDownloadedFile`). `downloadGemmaModel` resolves the package configuration first; disabled keeps the single-file path unchanged, enabled bypasses URL resolution, the Hugging Face fallback and the legacy storage-pressure check, and failures surface as typed errors. A task never starts a package install. A verified installed model is reused without download; activation refuses while the runtime holds a model and is recoverable from the durable activation record; readiness and lazy loading are unchanged.

**Evidence:**
- Source: `src/apps/worker/lib/runtime/worker_model_installer.dart`, `src/apps/worker/lib/worker_app_controller.dart`, `src/apps/worker/lib/runtime/model_package_installer.dart`
- Tests: `src/apps/worker/test/runtime/model_package_controller_test.dart` (2 passed with `--dart-define=WORKER_MODEL_PACKAGE_ENABLED=true --dart-define=WORKER_MODEL_PACKAGE_BASE_URL=https://cdn.example.test/gemma-4-e4b-it/v1/`; skipped without them)

### P9-PKG-G — Model package: progress UI, diagnostics and backup

**Status:** done

**Classification:** IMPLEMENTED_DEV_ONLY — widget tests; not seen on a device.

**Scope:** `WorkerModelDownloadProgressCard` keeps one bar; on the package path the title names the stage (Checking model, Downloading N%, Installing, Verifying model, Activating), a line shows MB done of total with speed and time left, and progress after the last byte is not shown as 99%. Legacy rendering is unchanged. Package events: `model.package.authenticated`, `resumed`, `reconciled`, `chunk_retry`, `repairing`, `verified`, `activated`, `recovered`, `already_installed`, `installed`, `state_unreadable`. Backup rules exclude only model files, package work files and package state.

**Evidence:**
- Source: `src/apps/worker/lib/ui/tabs/worker_models_tab.dart`, `src/apps/worker/android/app/src/main/res/xml/data_extraction_rules.xml`, `src/apps/worker/android/app/src/main/res/xml/backup_rules.xml`, `src/apps/worker/android/app/src/main/AndroidManifest.xml`
- Tests: `src/apps/worker/test/ui/model_package_progress_card_test.dart` (5)

### P9-PKG-H — Model package: acceptance

**Status:** blocked

**Classification:** host acceptance done; physical-device acceptance BLOCKED (no device connected).

**Evidence:**
- Commands (2026-12-06, `src/apps/worker`): `flutter test` → 905 passed, 2 skipped (flag-gated), 3 failed (the pre-existing three); package files with the package flag → 141 passed; `AGENTS.md` task/runtime gate → only the pre-existing summarize progress failure; `flutter analyze` → 126 issues, the same set as before the work (0 errors). Validators in an isolated copy: see `docs/modules/model-package-delivery.md` sync log.
- Prepared, NOT RUN: `src/apps/worker/integration_test/model_package_device_test.dart`, `src/apps/worker/integration_test/support/serve_model_package.py`, runbook in `docs/modules/model-package-delivery.md`.
- First production install (2026-12-07, phone `dev_H75XSEVFWTJY8AYX0AST98K2KH`, app 5.0.15, from `https://fibonai.app/model-packages/gemma-4-e4b-it/v1/`): `worker_app_events` shows `model.package.authenticated` and `model.package.resumed` (08:29:01 UTC), 55 `model.verify.passed`, then `model.package.verified` (catalog SHA-256), `model.package.activated`, `model.package.installed` and `model.ready` (08:37:42). Kill/reboot, memory and storage checks still NOT RUN.

**Known gaps:** MDL-017 to MDL-021 with real kills and reboot, MDL-030 to MDL-032, MDL-041, MDL-042 on a device, decoder and process memory on the reference phone, storage use. (Production key and origin: closed in P9-PKG-I.)

### P9-PKG-I — Model package: production key, origin and release signing

**Status:** done

**Classification:** IMPLEMENTED_DEV_ONLY — key, signature, origin and APK are live; no phone has installed the model from the package yet.

**Scope:** Ed25519 package key generated offline (private key only on the publishing workstation, outside the repository); public key `33be4999f7b8709a6d68743d6136f21a8b5f97b8c6a6de8a0b2d483f3fca1862` in `ModelPackageConfig.productionTrustedKeys`. The v1 package (55 chunks, `manifest.json` SHA-256 `bd92fdde…c879`, `manifest.sig`) is served by Caddy `file_server` at `https://fibonai.app/model-packages/gemma-4-e4b-it/v1/`. Worker app 5.0.15 (40115) is built with `WORKER_MODEL_PACKAGE_ENABLED=true` and that base URL. Release builds use their own signing config and `verifyReleaseSigningCertificate` fails the build unless the keystore certificate SHA-256 is `83da58af…47c5` (the certificate of every published APK); the Docker APK build now requires the keystore secret instead of letting AGP create a new debug key.

**Evidence:**
- Tests (2026-12-06, `src/apps/worker`): `test/config/model_package_config_test.dart` (published signature verifies under the compiled key, one changed byte is `SIGNATURE_INVALID`, empty trust list is `PACKAGE_TRUST_MISSING`); `test/runtime/model_package_controller_test.dart` with the package flag → 2 passed (a failed package install stays failed with no Hugging Face or single-file request). Full `flutter test` → 908 passed, 2 skipped, 3 failed (the same pre-existing three, reproduced on an untouched `1b1ccdd` worktree). `flutter analyze` → 126 issues, 0 errors (unchanged).
- Gradle: `:app:verifyReleaseSigningCertificate` passes with `key.properties` and with `~/.android/debug.keystore`, fails for a different certificate and for a missing keystore; `assembleRelease --dry-run` runs it before `preReleaseBuild`.
- Release APK `FibonAi-5.0.15-40115.apk`: SHA-256 `d128201852e80f8e3e0899025f520699856cbb759e0605fa070f04550e5c2120`, signer certificate `83da58af…47c5`, `zipalign -c -P 16` passed; served by `GET /worker/worker-app/release` (versionCode 40115) with `Content-Length` and `FibonAi.apk`.
- Origin (via the office proxy): `manifest.json` byte-exact, no `Content-Encoding` with `Accept-Encoding: gzip, br`, strong `ETag`, `Content-Length`, 206 with matching bytes, 304 on `If-None-Match`, 416 past the end, 404 for the directory and a missing chunk; all 55 chunks re-hashed on the server against the manifest.

**Known gaps:** on-device package install, kill/reboot recovery and memory (P9-PKG-H). The Docker APK build does not pass the package defines.

### P9-CICD-A — Stage CI/CD

**Status:** in_progress

**Classification:** IMPLEMENTED_DEV_ONLY — workflow and agent written and statically checked; no GitHub run and no server deployment through them yet.

**Scope:** `stage-release` workflow on push to `stage` (worker analyze and tests, signed APK, prerelease `stage-<sha>` with `stage-release.json`); systemd pull agent on the server that fast-forwards `/opt/edgemint`, rebuilds app services, publishes the APK and records the deployed commit. APK certificate `83da58af…47c5` checked in the workflow (keystore hash and `keytool`), in Gradle, with `apksigner`, and again by the agent. Fixed the `startup_failure` of every CI run: reusable `supply-chain.yml` requested `packages: write`, which `ci.yml` does not grant.

**Evidence:**
- `python3 tools/validate_ci_policy.py` → passed; YAML parse of `stage.yml` and `supply-chain.yml` → passed; `actionlint` NOT RUN (not installed).
- `bash -n` and ShellCheck 0.10.0 on `deploy/stage/edgemint-stage-agent.sh` → passed; `--print-apk-cert /tmp/FibonAi-5.0.15-40115.apk` → `83da58af…47c5`; corrupted copy → exit 1.
- Runbook: `docs/modules/stage-cicd.md`.

**Known gaps:** GitHub secrets and branch protection are set by the repository owner; first promotion, agent run on the server and phone update over 5.0.15 NOT RUN.
