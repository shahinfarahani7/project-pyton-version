# PostgreSQL Database Contract

PostgreSQL 18 is the only relational database for EdgeMint v5.0. The migrations in `database/sql` are the canonical schema source and are applied in lexical order by `tools/run_postgresql_migrations.sh`.

## Required capabilities

- `pgcrypto` for cryptographically strong UUID generation.
- Transaction-local tenant context through `set_config('app.workspace_id', value, true)`.
- `ENABLE` and `FORCE ROW LEVEL SECURITY` on workspace-owned tables.
- `FOR UPDATE SKIP LOCKED` for atomic queue claims, outbox claims and delivery claims.
- PL/pgSQL functions for ledger invariants, auto-assignment leasing, lease renewal, durable event delivery and acknowledgement.
- Integer `bigint` micro-EUR amounts only. Floating-point money is forbidden.
- PostgreSQL roles separate migration, runtime and read-only privileges.

Every request that touches workspace data must open a transaction and set `app.workspace_id` with `SET LOCAL` semantics before querying protected tables. Connection-pool reuse must never carry tenant context beyond the transaction.

## FibonAI consensus migrations (dev path)

These files are additive and idempotent (`CREATE TABLE IF NOT EXISTS`). They have been applied only to throw-away scratch databases, never to a real database.

| File | Purpose |
|---|---|
| `database/sql/054_fibonai_consensus.sql` | Consensus sessions, assignments (slots A/B/C only), responses, decisions, intent-only settlement plans |
| `database/sql/055_consensus_events.sql` | Consensus test log and experiment run/case tables |
| `database/sql/056_dev_restart_recovery.sql` | Durable uploaded-input blobs and dev assignment leases |

`056` stores input bytes with a SHA-256, workspace id and expiry. Operational logs must not contain those bytes. Re-applying `056` is safe. These tables have no row-level security, matching the other dev FIBON tables.
