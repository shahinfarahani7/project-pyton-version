# Module map — change one area without re-reading the whole system

> **Purpose:** each module page lists the code, contracts, SQL, tests, invariants and open conflicts for one area. To change an area, read its page and the files it names. Search outward only when the page or a real stack trace points there.
> **Authority:** [EDGE-MINT-TARGET-ARCHITECTURE-v2.md](../EDGE-MINT-TARGET-ARCHITECTURE-v2.md) and [production/canonical-decisions.yaml](../../production/canonical-decisions.yaml) win over these pages. A module page describes **current code**; where code and authority disagree the page says so and links the entry in [CONFLICTS.md](CONFLICTS.md).
> **Last synced with code:** 2026-12-01 at commit `dff4085` (branch `master`).

## Docs-first workflow

1. **Before coding**, open the module page for the area. If the feature is new, add its section (behavior, routes, data, invariants, tests to add) to that page, or create a page from the template below and add a row to the index.
2. Implement the code and tests named in that section.
3. Update the page's **Status** line and **Sync log** with the commit, real commands and PASS / FAIL / BLOCKED / NOT RUN. Never record a check that was not run as passing.
4. If the change contradicts canonical decisions or another module, add or update an entry in [CONFLICTS.md](CONFLICTS.md) instead of silently choosing one side.
5. Formal plan tasks still follow [.cursor/rules/architecture-plan-todo.mdc](../../.cursor/rules/architecture-plan-todo.mdc) (`plan/TODO.md` and `plan/phases/`).

## Index

| Module | Page | Main code | Touch this page when you change… |
| --- | --- | --- | --- |
| Accounts, email sign-in and admin access | [auth-and-accounts.md](auth-and-accounts.md) | `src/backend/edgemint/dev/email_otp.py`, `services/api_gateway.py` (`/auth/*`), `security/account_audience.py`, `operations/portal_admin.py`, `operations/admin_handoff.py` | login, sign-up, OTP email, app vs portal accounts, admin emails, handoff codes |
| FIBON credit, Stripe top-ups and platform settings | [fibon-credit-and-billing.md](fibon-credit-and-billing.md) | `src/backend/edgemint/billing/` (`customer_fibon_store.py`, `fibon_wallet_rules.py`, `stripe_checkout.py`, `platform_settings.py`, `app_fibon.py`), `operations/fibon_admin.py` | wallets, task charging, purchases, admin grants, Settings page, app balance |
| Worker app diagnostics (event logs) | [worker-app-diagnostics.md](worker-app-diagnostics.md) | worker `lib/runtime/worker_event_recorder.dart`, `worker_model_events.dart`, `worker_crash_reporter.dart`; backend `workers/app_events.py` | phone-side logging, crash capture, `/workers/{id}/logs:batch`, operations Logs page |
| Portals, domains and reverse proxy | [portals-and-domains.md](portals-and-domains.md) | `src/apps/customer-portal/nginx.conf`, `src/apps/operations-portal/nginx.conf`, `src/apps/marketing-site/src/config/env.js` | public URLs, nginx proxy paths, CSP/same-origin auth |
| Signed chunked model package delivery | [model-package-delivery.md](model-package-delivery.md) | worker `lib/runtime/model_package_installer.dart`, `model_package_signature.dart`, `model_package_state.dart`, `resumable_model_download.dart`; Android `ModelPackagePlugin.kt`, `ZstdChunkDecoder.kt`, `src/main/cpp/` | model package manifest, signing keys, chunk download, native zstd decoder, install recovery |
| Stage CI/CD (master to stage to fibonai.app) | [stage-cicd.md](stage-cicd.md) | `.github/workflows/stage.yml`, `deploy/stage/edgemint-stage-agent.sh` | release pipeline, APK signing in CI, server deploy agent |
| Worker task routing, OCR, summarize, model sessions | [cursor/TASK-TYPE-REGRESSION-PLAYBOOK.md](../../cursor/TASK-TYPE-REGRESSION-PLAYBOOK.md) | worker `lib/tasks/`, `lib/runtime/`, `lib/inference/` | task types, handlers, execution plans, OCR/LLM runtime |
| Worker task delivery and app update | [.cursor/rules/worker-task-delivery.mdc](../../.cursor/rules/worker-task-delivery.mdc), [.cursor/rules/worker-app-update.mdc](../../.cursor/rules/worker-app-update.mdc) | `services/worker_registry.py`, worker assignment loop and updater | claim/complete loop, heartbeats, APK release |

Older, broader specs (product, security, SRE) live under `docs/02-product/`, `docs/07-security/`, `docs/08-sre/`. They describe the GA1 target and are not updated for every code change.

## Module page template

```markdown
# <Module name>

> **Status:** <IMPLEMENTED_DEV_ONLY | IMPLEMENTED_PRODUCTION | PARTIAL | PLANNED> — one sentence on what is and is not proven.
> **Owner files:** <paths>

## What it does
## Flows / routes
## Data (SQL migrations, tables)
## Configuration
## Invariants (must not break)
## Tests (paths and the command that runs them)
## Known gaps and conflicts (link CONFLICTS.md IDs)
## Sync log (date, commit, what changed, checks run with result)
```

## Recent changes not yet in a module page

| Commit | Change | Where it is recorded |
| --- | --- | --- |
| `origin/worker-mascot-animations` `359ec03` (not merged) | Older version of the mascot run/sleep animations, branched from `gemma` | `master` already ships the mascot (`ec540a3`, `1171024`); the branch conflicts with it — see [CONFLICTS.md](CONFLICTS.md) C-09 |
| `17ee4d7` + 2026-12-01 catalog change | Background removal withdrawn: no handler in the APK, catalog marks it non-executable | [PROJECT-OVERVIEW.md](../PROJECT-OVERVIEW.md) pipeline table; [CONFLICTS.md](CONFLICTS.md) C-05; plan P9-AUDIT-13 |
