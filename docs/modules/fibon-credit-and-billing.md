# FIBON credit, Stripe top-ups and platform settings

> **Status:** IMPLEMENTED_DEV_ONLY. The store and settings SQL passed against a scratch PostgreSQL 18 database (P9-AUDIT-11). No live Stripe payment has been made. The portal purchase routes are mounted by the development BFF router (`edgemint.dev.portal_api`). This module **does not follow** the GA1 money decisions (EUR, micro-EUR, tokens disabled); see [CONFLICTS.md](CONFLICTS.md) C-06 and C-07.
> **Owner files:** `src/backend/edgemint/billing/customer_fibon_store.py`, `fibon_wallet_rules.py`, `stripe_checkout.py`, `platform_settings.py`, `app_fibon.py`; `src/backend/edgemint/operations/fibon_admin.py`; `src/backend/edgemint/economy/fibonai_token.py` (quote); `src/backend/edgemint/dev/portal_api.py` (purchase routes); `src/backend/edgemint/services/operations.py` (admin routes); UI: customer `BillingPage.vue`, operations `PortalCreditPage.vue`, `AppFibonPage.vue`, `SettingsPage.vue`.

## Units

| Quantity | Unit | Type |
| --- | --- | --- |
| FIBON | atomic units, 1 FIBON = 10 000 atomic (`cached_economy().atomic_units_per_token`) | integer (`bigint` in SQL) |
| Money | micro-USD; Stripe receives whole cents (1 cent = 10 000 micro-USD) | integer |

No floating point is used for amounts. `whole()` rejects non-`int` values.

## Portal (customer) wallets

- Each workspace has two wallets in `customer_fibon_wallets`: `free_monthly` and `paid`. Invariant enforced by a CHECK: `available + reserved + spent + expired = funded`, all ≥ 0.
- `free_monthly` is funded with the monthly allowance (Settings → `monthlyFreeFibonAtomic`, default 1 500 FIBON). When the month changes (UTC `YYYY-MM`), the unused free balance expires and the new allowance is funded.
- `paid` holds Stripe purchases and admin grants and never expires.
- A task reserves `charge_atomic` from the quote, free wallet first, then paid (`reserve`). Settlement moves the hold to `spent`; a failed, cancelled or expired task releases it. A released hold whose free part belongs to a closed month expires that part instead of returning it.
- Every movement is a journal row (`customer_fibon_journal`) with one positive integer amount. Reservations: `customer_fibon_reservations`; grants: `customer_fibon_grants`; purchases: `customer_fibon_purchases`.
- `fibon_store()` returns the PostgreSQL store when a database URL is configured, otherwise an in-memory store with the same rules (tests, local runs).
- Removed in `fdfbd39`: the 1 000 000 FIBON sign-up grant, `POST /v1/workspaces/{id}/wallets` and the Add wallet UI.

## Stripe Checkout top-ups

| Step | Route / code |
| --- | --- |
| Purchase limits and price | `GET /v1/workspaces/{id}/fibon-purchases/config` → `{priceMicroUsdPerFibon, minMicroUsd, maxMicroUsd, currency: "usd"}` (price `null` when Stripe is not ready) |
| Create purchase | `POST /v1/workspaces/{id}/fibon-purchases` with whole-cent `amountMicroUsd` between min and max; FIBON = `amount_micro_usd * 10000 // price` (price snapshotted on the purchase); returns the Checkout URL |
| Webhook | `POST /v1/payments/stripe/webhook` (api-gateway, not behind the dev BFF check). Verifies `Stripe-Signature` with the stored webhook secret; a paid `checkout.session` credits the paid wallet once per session; a failed/expired session marks the purchase failed |

Stripe is "ready" only when `stripeEnabled`, a price, the secret key and the webhook secret are all set.

## Platform settings (operations portal → Settings)

Stored in `platform_settings` with append-only `platform_settings_history` (secret changes recorded as `{"changed": true}`). Read through a 5-second cache, so changes reach every service without restart. Price changes apply only to new tasks and purchases.

| API name | Meaning | Default |
| --- | --- | --- |
| `fibonPriceMicroUsd` | Price of 1 FIBON | unset (purchases disabled) |
| `monthlyFreeFibonAtomic` | Monthly free allowance | 1 500 FIBON |
| `purchaseMinMicroUsd` / `purchaseMaxMicroUsd` | Purchase bounds | 5 USD / 500 USD |
| `taskPriceAtomic` | Charge per portal task | from `quote_accepted_task()` |
| `taskRewardAtomic` | App (worker) reward per task, must be ≤ task price | from the quote |
| `maxGrantAtomic` | Largest single admin grant | 100 000 FIBON |
| `stripeEnabled` | Stripe on/off | `false` |
| `stripeSecretKey`, `stripeWebhookSecret`, `stripePublishableKey` | Fernet-encrypted with `EDGEMINT_SETTINGS_ENCRYPTION_KEY`; API shows last 4 characters only | unset |

## App (worker account) FIBON

- `app_fibon.py`: an app account's balance = task credits of all phones linked to it (`worker_fibonai_credits` joined through `worker_devices.account_principal_id`) + admin grants (`app_fibon_grants`). Task credits stay per device; nothing is copied. The worker app falls back to the device balance when no account is linked (`lib/runtime/worker_fibonai_earnings.dart`).

## Admin grants (operations portal)

| Route | Purpose |
| --- | --- |
| `GET /internal/operations/portal-users`, `POST /internal/operations/portal-users/{workspace_id}/fibon-grants` | List portal workspaces, grant FIBON to the paid wallet |
| `GET /internal/operations/app-accounts`, `POST /internal/operations/app-accounts/{principal_id}/fibon-grants` | List app accounts, grant FIBON |
| `GET/PUT /internal/operations/settings` | Settings page |

Grants need a reason (≤ 500 chars), an idempotency key (≤ 128 chars) and an amount ≤ `maxGrantAtomic`.

## Invariants

- Integer amounts only; never float or `Decimal` conversions for FIBON or USD.
- A Stripe session credits at most once; credit only after signature verification and `payment_status == "paid"`.
- Wallet rows stay balanced (SQL CHECK); journal amounts are positive.
- Stripe secrets are never returned by any API.

## Tests

`src/backend/tests/billing/test_fibon_postgres.py` (needs PostgreSQL), `test_platform_settings.py`, `test_stripe_checkout.py`; `src/backend/tests/dev/test_customer_fibon_store.py`, `test_fibonai_task_settlement.py`, `test_fixtures.py`; `src/backend/tests/operations/test_fibon_admin_endpoints.py`; operations-portal `src/pages/FibonAdminPages.test.js`; customer-portal `src/pages/BillingPage.test.js`; worker `test/runtime/worker_fibonai_earnings_test.dart`.

## Known gaps and conflicts

- C-06 USD/FIBON purchases vs canonical EUR micro-EUR and Stripe Billing; C-07 FIBON as a purchasable unit vs `token.enabled: false`; C-08 new workspace-scoped tables have no row-level security. See [CONFLICTS.md](CONFLICTS.md).
- `POST /v1/workspaces/{id}/fibon-purchases`, its `/config` and `POST /v1/payments/stripe/webhook` have no OpenAPI entry (recorded in P9-AUDIT-11).
- Customer-facing price: `BillingPage.vue` shows the USD price per FIBON for top-ups, while [PROJECT-OVERVIEW.md](../PROJECT-OVERVIEW.md) states that customers never see prices. Product owner must decide which statement holds (part of C-06).

## Sync log

| Date | Commit | Change | Checks |
| --- | --- | --- | --- |
| 2026-12-01 | `fdfbd39` | Page created from current code and P9-AUDIT-11 | Backend (Python 3.13.18, cwd `src/backend`): `src/backend/tests/billing/`, `test_customer_fibon_store.py`, `src/backend/tests/operations/` (incl. `test_fibon_admin_endpoints.py`) passed; `test_fibon_postgres.py` 5 tests skipped (no PostgreSQL). Customer portal `BillingPage.test.js` passed within the 49-test suite (Node 24.21.0, scratch install). Operations portal tests NOT RUN in this sync. |
