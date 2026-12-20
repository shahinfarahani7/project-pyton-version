# FibonAI MVP Consensus — Implementation Report (model-free revision)

> **Date:** 2026-12-19 · **Baseline:** `master` at `c1dd08e` (the working tree is uncommitted) · **Status:** implemented behind disabled flags in the dev dispatch path; **not production ready**.
>
> **Revision note.** The first version of this report described an embedding and NLI design. That design was removed. The backend now needs **no ML model, no ML package and no model download**. Agreement is decided by deterministic lexical comparison (Jaccard plus Levenshtein) and task-specific rules. Every ML blocker from the first version is gone. The limits of lexical comparison are in section 9.

## 1. Outcome

A fixed three-worker, off-chain consensus engine exists in the backend and is wired into the dev task path that phones use. It runs only when `EDGEMINT_CONSENSUS_ENABLED=true` (or `enabled: true` in the policy) and only for configured text task types.

- Every consensus task uses exactly three workers with distinct known owners, in one round. There is no expansion and no replacement.
- Agreement is decided by response validation, deterministic task checks, a lexical similarity score and an eight-row decision table. No model runs on the backend, and the comparison uses no network.
- A comparison that fails (too long, empty after normalization, time budget exceeded, internal error) is **never** agreement.
- Settlement is calculated into an immutable, hashed plan and recorded as an intent only. No FIBON is paid, and nothing touches a blockchain.
- Unanswered pinned slots are re-queued from the database after a worker-registry restart (section 7, "Assignment recovery").

The worker result upload was secured first: uploads are bound to an assignment-scoped capability token, and rewards never follow the client-reported `metrics.deviceId`. With consensus disabled, the existing single-worker path is unchanged, and tests prove it.

Not done:

- **Real settlement.** Not approved.
- **Live phone test.** No phones were used.
- **Semantic accuracy.** Not measured and not claimed (section 9).

## 2. Mandatory safeguards

| # | Safeguard | Result |
|---|---|---|
| 1 | Secure the submission endpoint first; capability tokens; never trust a client device ID | **PASS.** `security/assignment_capability.py` provides HMAC tokens bound to assignment, task and server-resolved device. Rewards follow the token device. Consensus uploads always require a token. The legacy route accepts token-less uploads (rewards withheld) unless `EDGEMINT_ASSIGNMENT_CAPABILITY_REQUIRED=true`. |
| 2 | No production financial operations | **PASS.** The schema pins `enableRealTokenSettlement: false` and `settlement: intent_only`; config validation rejects anything else. The engine only reaches `IntentOnlyExecutor`. `OnchainSettlementExecutor` raises `SETTLEMENT_ONCHAIN_BLOCKED`. No contract was deployed or changed. |
| 3 | Flag-off behavior unchanged, proven by tests | **PASS.** `test_dev_integration.py` covers flag-off dispatch, completion and settlement. The full pre-existing suite passes (section 8). |
| 4 | Exactly three distinct assignments at app and DB level | **PASS (application and PostgreSQL).** `test_consensus_postgres.py` ran against a scratch PostgreSQL 18.7: a fourth slot and a duplicate device or owner are rejected by the database. |
| 5 | No change to tokenomics, governance, ERC20Votes, architecture v2 or financial policies | **PASS.** Settlement reuses `split_released` unchanged. |
| 6 | No ML install or model download | **PASS.** No ML dependency exists in `pyproject.toml` or the lock files, none was installed, and nothing was downloaded. `test_config.py` scans the consensus package imports and `pyproject.toml` to keep it that way. |
| 7 | Logical batches with tests after each | **PASS** (section 8). |
| 8 | Formal PostgreSQL execution path untouched | **PASS.** `workers/assignments.py`, `routing/*`, `results/*` and migrations 001–053 are unchanged. |
| 9 | Stop before deployment, real settlement or irreversible operations | **PASS.** Nothing deployed, committed or pushed. Migration 054 was applied only to a throw-away container that was then removed. |

## 3. Existing architecture audit (summary)

- **Live path:** Docker runs `EDGEMINT_ENVIRONMENT=development`, so the dev path is the one in use.
  - `dev/portal_api.py` → `fixtures.create_dev_task`, then reserve FIBON, register the input and enqueue an assignment.
  - Queue: `dev/worker_assignments.py`, in memory in worker-registry.
  - Claim: `GET /assignments:next`.
  - Upload: `POST /v1/dev/worker/tasks/{id}/output` on api-gateway.
- **Formal path** (`workers/assignments.py`, leases, `result_candidates`, `reward_entitlements`): mounted but not fed, and it blocks multi-worker execution. Left untouched.
- **Existing verification:** `verification/consensus.py` requires identical hashes and is not wired in. `verification/engine.py` "confidence" is hash-derived. Neither was reused.
- **Money:** the customer FIBON ledger (migration 051) reserves and then spends or releases. `split_released` already encodes the consensus split for 400000 atomic units. There is no treasury ledger, no worker wallet address and no blockchain code. Canonical decisions say `token.enabled: false`.
- **Workers:** the owner is `worker_devices.account_principal_id` (nullable). `workers.trust_bps` exists but nothing updates it.

## 4. Architectural decisions

1. **Dev path integration, Postgres state.** Phones only exercise the dev path, so consensus integrates there. All consensus state lives in PostgreSQL tables because api-gateway and worker-registry are separate processes. Without a database, consensus refuses to start (`CONSENSUS_REQUIRES_DATABASE`) except in tests.
2. **Selection in worker-registry.** It knows which phones are polling. A device without a linked owner is not eligible.
3. **Pinned slots.** Slot IDs are `{taskId}.A`, `.B` and `.C`. Each is pinned to its selected device. A slot that fails or times out is not replaced.
4. **Blind upload responses.** The consensus upload returns `{"status": "received"}` for accepted, duplicate and late responses alike, and evaluation runs after the response is sent.
5. **Integer scores.** Jaccard, Levenshtein and the final score are integer milli values. Thresholds and weights are milli integers. The threshold (850) is labelled `experimental`.
6. **Payload hash from immutable fields.** The hash covers the task row's type, input and instructions.
7. **Comparison failure is not agreement.**
   - An input over the character limit, an input with no comparable content, or a comparison that exceeds its time budget fails only its own pairs (`evaluation_failed`, never `agree`).
   - An internal error becomes `ComparisonUnavailable` and keeps the session in evaluation; retries are spaced by the evaluation lease and bounded by `maximumComparisonAttempts` (3). After that the session becomes `failed` (`CONSENSUS_EVALUATION_UNAVAILABLE`), never a decision.
8. **Settlement intent only.** The plan is built and hashed, an `intent_recorded` attempt is stored, and the customer reservation stays `reserved`. No-consensus, execution-failure and cancellation outcomes keep funds reserved (`hold_pending_approval`).
9. **Lexical comparison, frozen per session.** The algorithm id, weights, threshold, character limit, time budget, normalization version and required fields are copied into each session's config snapshot and hashed. A running session never changes when the policy changes (C33).
10. **Rejected alternatives.** Reusing the formal assignment path (structural blockers), a web3 executor (no chain, excluded by canonical decisions), embeddings or NLI (replaced by this revision), and a stemming or synonym library (a new dependency with unmeasured behavior).

## 5. Task lifecycle

```mermaid
stateDiagram-v2
    [*] --> created
    created --> awaiting_funds_reservation
    awaiting_funds_reservation --> funds_reserved
    awaiting_funds_reservation --> failed: insufficient balance
    funds_reserved --> awaiting_eligible_workers
    awaiting_eligible_workers --> dispatching: 3 independent workers
    awaiting_eligible_workers --> execution_failed: selection deadline
    dispatching --> collecting_responses
    collecting_responses --> validating_responses: 3 responses or deadline
    validating_responses --> execution_failed: fewer than 2 valid
    validating_responses --> evaluating_consensus
    evaluating_consensus --> consensus_reached
    evaluating_consensus --> no_consensus
    evaluating_consensus --> failed: comparison unavailable after retries
    consensus_reached --> settlement_pending
    settlement_pending --> settling: approved executor only
    settling --> settled
    settling --> settlement_pending: retryable failure
    no_consensus --> refund_pending
    execution_failed --> refund_pending
    failed --> refund_pending
    cancelled --> refund_pending
    refund_pending --> refunded
```

- `cancelled` is reachable from every pre-dispatch state and from `collecting_responses`.
- Portal status: `consensus_reached` → `succeeded` with the selected original response; `no_consensus` → `failed` with `NO_CONSENSUS`; execution or evaluation failure → `failed` with the reason code.
- Every transition is written to `consensus_state_transitions`.

## 6. Files

**New**

- `src/backend/edgemint/security/assignment_capability.py`: capability tokens.
- `src/backend/edgemint/consensus/`:
  - `similarity.py`: normalization, Jaccard, exact bit-parallel Levenshtein, weighted formula, typed comparison errors.
  - `deterministic_checks.py`: task-specific conflict rules.
  - `agreement.py`, `validation.py`, `decision.py`, `config.py`, `errors.py`, `states.py`
  - `selection.py`, `engine.py`, `settlement.py`, `records.py`, `repository.py`, `sql_repository.py`
  - `metrics.py`, `reference_tasks.py`
- `src/backend/edgemint/dev/consensus_bridge.py`: dev integration, including `recover_pinned_assignments`.
- `dsl/policies/consensus/fibonai-mvp-consensus-v1.yaml`, `dsl/schemas/consensuspolicy.schema.json`
- `src/shared/consensus/reference-tasks-v1.yaml`, `src/shared/consensus/lexicon-v1.json` (version 1.1.0). Persian words live here because `LANGUAGE-POLICY.md` allows RTL text under `src/shared/**` but not in backend source.
- `database/sql/054_fibonai_consensus.sql`
- `tools/consensus_calibration.py`, `artifacts/consensus/calibration-deterministic-2026-12-19.json`
- `src/backend/tests/consensus/`: `conftest.py`, `harness.py`, `fixtures/calibration/pairs.jsonl`, `test_similarity.py`, `test_deterministic_checks.py`, `test_agreement.py`, `test_validation.py`, `test_decision_table.py`, `test_config.py`, `test_engine.py`, `test_assignment_capability.py`, `test_dev_integration.py`, `test_calibration_dataset.py`, `test_consensus_postgres.py`

**Removed in this revision**

- the ML package under `src/backend/edgemint/consensus/` (embedding, NLI and runtime adapters), the scripted ML fakes module, the real-model test module, and the `--mode models` calibration path.

**Modified** (earlier work, unchanged in this revision unless noted)

- `settings.py` (capability secret), `dev/worker_assignments.py`, `dev/dev_worker_api.py`, `dev/fixtures.py`, `dev/assignment_bridge.py`, `services/api_gateway.py`.
- `services/worker_registry.py`: dispatch route, `:fail` forwarding, `:started` mapping, dispatch sweep and (this revision) the recovery call in that sweep.
- `plan/TODO.md`, `plan/audit-matrix.md`, `plan/phases/phase-10-fibonai-consensus.md`, `docs/modules/CONFLICTS.md` (C-24).

The worker app (Dart/Kotlin) is not changed.

## 7. Component notes

- **Policy and configuration** (`config.py`, policy YAML, JSON schema):
  - `spec.comparison`: `algorithm = lexical-jaccard-levenshtein-v1`, `normalizationVersion = lexical-norm-1`, `jaccardWeightMilli = 600`, `levenshteinWeightMilli = 400` (the weights must sum to 1000), `maximumComparisonChars = 10000`, `comparisonTimeBudgetMs = 2000`.
  - `spec.similarityThresholdMilli = 850`, `spec.retries.maximumComparisonAttempts = 3`, and `spec.taskRequiredFields` (structured task types only).
  - The algorithm version is `fibonai-mvp-consensus-2`. A snapshot saved by the earlier ML design lacks the new keys and is rejected (`CONSENSUS_SNAPSHOT_INCOMPATIBLE`).
  - Validation also rejects: worker count other than 3, maximum other than 3, minimum agreement other than 2, rounds other than 1, expansion or replacement, real settlement, task cost other than 40, a non-conserving split, unbounded retries, and out-of-range comparison values.
  - Database column names are unchanged: `inference_attempts` now stores comparison attempts, and `model_versions` stores the comparison descriptor (algorithm, weights, threshold, normalization version, `mlModels: []`). Migration 054 carries `COMMENT ON COLUMN` notes saying so.
- **Lexical comparison** (`similarity.py`):
  - **Folding:** Unicode NFKC; Persian, Arabic-Indic and ASCII digits to ASCII; Arabic yeh, kaf, teh marbuta and alef variants to the Persian forms; tatweel, harakat and bidi or format characters removed; ZWNJ to a space; dash, quote and Persian punctuation mapped; case folded.
  - **Tokens:** a number glued to letters is split (`5kg` → `5`, `kg`); hyphenated letter words are split; identifiers such as `ORD-2041` stay whole; `'s` is stripped; numbers are canonical (`1,250.00`, `1.250,00` and `1250` are equal; `3,5` is a decimal comma). **Negation words are never removed** as stop words.
  - **Jaccard** on token sets. **Levenshtein** is the exact edit distance on the normalized text, computed with the Myers/Hyyrö bit-parallel algorithm, which needs memory linear in the input. A two-row reference implementation is kept in the tests and the two agree.
  - **Final score:** `(600 * Jaccard + 400 * Levenshtein) // 1000` in integer milli. An exact normalized match scores 1000.
  - **Bounds:** the character limit is checked first, the time budget is checked every 256 steps, and the empty case has its own error. 10,000 characters take about 43 ms (section 10).
- **Deterministic checks** (`deterministic_checks.py`): the **subset rule**. Two values conflict only when both sides state values of the same kind and neither set contains the other, so an extra non-conflicting detail never rejects a response.
  - Kinds: unitless numbers, quantities (unit conversion by dimension: mass, length, volume, time, percent, currency, rial/toman), dates, times (including a bare `5 pm`), identifiers and a leading yes/no word.
  - **Negation** is scoped to about three content words, ended by prepositions and clause breaks, and the affirmed side is compared with the negated side. A negated aside is not a conflict.
  - **Antonyms** come from the shared lexicon, on word stems.
  - **Structured JSON:** required fields, extra keys allowed, at least one shared field, and per-path type, array-length and value checks.
  - **Classification:** the normalized label must be equal.
  - A conflict overrides a high similarity score.
- **Validation** (`validation.py`): strategies `free_text`, `classification` and `structured_json`. A response that is too long, empty, in an unsupported script, or without comparable content is invalid, never truncated. Responses are inert data.
- **Agreement** (`agreement.py`): `evaluate_pairs` returns, per pair, the status (`agree`, `disagree`, `evaluation_failed`), the milli scores, the conflicts and the reasons (`DETERMINISTIC_CONFLICT`, `SIMILARITY_BELOW_THRESHOLD`, `RESPONSE_NOT_VALID`, or the comparison error code).
- **Decision and selection** (`decision.py`): the table from spec section 11. Full consensus picks the highest summed similarity, then the lowest slot. Two competing majorities give an ambiguous no-consensus result.
- **Worker selection** (`selection.py`): CSPRNG shuffle, then the first worker per distinct owner; eligibility needs active status, a known owner, a recent heartbeat, availability, model readiness and `trust_bps ≥ 5000`.
- **Settlement** (`settlement.py`): hashed plan, `verify_plan` rejects tampering, intent-only executor at runtime, ledger executor for tests only, reconciliation for a session left in `settling`.
- **Reputation and reference tasks:** append-only events and a versioned reference registry, both flag-off. A database CHECK forbids "fraud" kinds. No slashing, and `workers.trust_bps` is not changed.
- **Assignment recovery** (`consensus_bridge.recover_pinned_assignments`, called from the worker-registry sweep):
  - **Why:** the worker-registry queue is in memory. After a restart, or a crash between the persisted dispatch and the enqueue, a session can sit in `collecting_responses` while no phone is offered its slots.
  - **What it does:** for each session in `collecting_responses`, it re-queues each slot that has no response and whose deadline has not passed, pinned to the device stored in `consensus_assignments`. It skips a slot the process already knows, so the sweep is idempotent.
  - **What it never does:** select a worker, change a device, or create an assignment. A session cannot gain a fourth slot, and the schema change is zero.
  - **Known edge:** a phone that was still running a slot before the restart may be offered it again. Its second upload is acknowledged and not stored (a duplicate).
- **Observability:** in-process counters, including `comparison_latency_ms` and `comparison_pair_failures`, at `GET /internal/dev/consensus/metrics`. Logs carry IDs, never prompts or responses. No Prometheus or OTel export exists in the repository to reuse.

## 8. Tests executed

All commands ran from `src/backend` with `PYTHONPATH=.` and `.venv/bin/python` (CPython 3.13.14) unless stated. "No DB" means `EDGEMINT_DATABASE_URL` was unset.

| Check | Config | Result |
|---|---|---|
| `pytest -q tests` | No DB | **PASS.** 1207 passed, 29 skipped. The skips are 23 pre-existing skips plus 6 PostgreSQL consensus tests. A skip is not a pass. |
| `pytest -q tests/consensus` | No DB | **PASS.** 255 passed, 6 skipped (PostgreSQL). |
| `pytest -q tests/consensus` | Scratch PostgreSQL 18.7 | **PASS.** 261 passed, **0 skipped**. The PostgreSQL tests ran. |
| `pytest -q tests/billing/test_fibon_postgres.py` | Scratch PostgreSQL | **PASS.** 5 passed. |
| `pytest tests/dev/test_email_otp.py`, `src/backend/tests/security/test_api_gateway_auth.py` | Fresh scratch DB (migrated, dev seed) | **PASS.** 50 passed; 2 passed. |
| `pytest tests/dev/test_dev_worker_output_validation.py`, `test_dev_worker_inputs.py`, `test_portal_task_running.py` | Fresh scratch DB each | **PASS.** 8, 2 and 7 passed. |
| `pytest tests/dev/test_portal_api.py` | Fresh scratch DB | **FAIL, pre-existing.** 17 passed, 2 failed (`test_api_key_submission_returns_the_task_result`, `..._returns_a_failed_task`, `TASK_RESULT_TIMEOUT`). The same two fail on a `git archive` of `c1dd08e` against the same kind of database. |
| `ruff check .` | | **PASS.** |
| `mypy edgemint` | | **PASS.** 284 files, no issues. |
| `git diff --check` | | **PASS.** |
| `python3 tools/validate_sql.py`, `validate_dsl.py`, `validate_docs.py`, `validate_production_pack.py` | | See section 8.2. |
| `python tools/consensus_calibration.py` | | **PASS.** Artifact written (section 10). |
| `flutter analyze` / `flutter test` | | NOT RUN: no Dart or Kotlin files changed. |
| Live phones | | NOT RUN. |

**Notes on the database runs**

- `postgres:18-bookworm` (digest `sha256:d010eedf02d9fddccef1645e12d6ea4154b2b412606e130bc2149740613fcbc0`, PostgreSQL 18.7) ran as a throw-away container on a random `127.0.0.1` port with a random password. All 55 migrations (through 054) were applied with `tools/run_postgresql_migrations.sh`, then the idempotent dev seed `database/seed/dev_mock_data.sql` where the dev tests need it. The container and its volume were removed afterwards.
- The dev portal tests are order- and state-dependent against a persistent wallet (they reserve FIBON and never release it), so they were run against a fresh database each.
- Running the whole suite with `EDGEMINT_DATABASE_URL` set is not a supported configuration: unrelated tests then fail (for example, a settings test that expects no database URL). The consensus tests now use the in-memory FIBON store (`src/backend/tests/consensus/conftest.py`) so they give the same result with or without a database.
- The five PostgreSQL consensus tests had **never executed** before this run, and two of them were broken by the harness rewrite (a removed `groups` argument). That is fixed, and a sixth test covers recovery against the SQL repository.

### 8.1 Scenario matrix

| ID | Result | Evidence |
|---|---|---|
| C01 | PASS | `test_engine.py::test_c01_c30_full_consensus_and_settlement_plan` |
| C02–C04 | PASS | `test_c02_c03_c04_c31_majority_consensus` |
| C05 | PASS | `test_c05_c26_no_consensus_holds_funds_and_never_adds_a_worker` |
| C06 | PASS | `test_c06_two_competing_pairs_is_ambiguous_no_consensus` (5 kg against 6 kg is a quantity conflict) |
| C07 | PASS | `test_c07_similar_but_contradictory_pair_is_not_a_majority`; `test_deterministic_checks.py` negation tests |
| C08 | PASS | `test_c08_two_valid_plus_one_invalid_is_majority` |
| C09 | PASS | `test_c09_c27_*` |
| C10 | PASS | `test_c10_*` |
| C11 | PASS (memory and PostgreSQL) | `test_c11_*`; `test_duplicate_response_is_ignored_by_the_database` |
| C12 | PASS (memory and PostgreSQL) | `test_c12_*`; `test_database_rejects_a_fourth_slot_and_duplicate_owner_or_device` |
| C13 | PASS | `test_c13_*`, `test_response_after_deadline_but_before_sweep_is_late` |
| C14, C15 | PASS | `test_c14_c15_comparison_outage_*`, `test_c14_transient_comparison_outage_recovers_*` (a flaky comparator that fails in `normalize` or `score`), `test_response_beyond_the_comparison_limit_is_never_agreement` |
| C16 | PASS (memory) | `test_c16_*`; recovery tests in `test_dev_integration.py` and `test_consensus_postgres.py` |
| C17 | PASS (memory, 8 threads; PostgreSQL, 4 threads) | `test_c17_*`; `test_concurrent_finalization_on_postgres_yields_one_decision` |
| C18, C19 | PASS (in-memory ledger; no blockchain exists, so a real RPC is NOT TESTED) | `test_c18_*`, `test_c19_*` |
| C20 | PASS | `test_c20_*`, `test_insufficient_balance_creates_no_session_and_dispatches_nothing` |
| C21 | PASS | `test_c21_*`, `test_too_few_online_workers_waits_without_reducing_the_quorum` |
| C22 | PASS | `test_c22_valid_minority_is_not_classified_as_fraud` |
| C23 | PASS (lexical layer) | `test_deterministic_checks.py` and `test_similarity.py` Persian cases; `test_persian_and_arabic_script_variants_reach_consensus_and_a_numeric_contradiction_does_not` |
| C24, C25 | **REMOVED.** They tested real ML models, which no longer exist. The lexical limitations replace them (section 9, tests marked `KNOWN LIMITATION`). | |
| C26 | PASS | `test_c05_c26_*`, a fourth phone gets nothing |
| C27 | PASS | `test_c09_c27_*` |
| C28 | PASS (memory and PostgreSQL) | `test_c28_*` |
| C29 | PASS | `test_config.py::test_c29_*` |
| C30, C31 | PASS (plan and intent; no payment) | `test_c01_c30_*`, `test_c02_c03_c04_c31_*` |
| C32 | PASS with the refund policy enabled in the test; the default stays `hold_pending_approval` | `test_c32_*` |
| C33 | PASS: changing weights, the threshold and the character limit mid-session does not alter the session | `test_c33_*` |
| C34, C35 | PASS | `test_validation.py::test_c34_*`, `test_engine.py::test_c34_*`, `test_c35_*` |

Additional coverage for this revision: identical responses, minor spelling, Persian and Arabic variants, numeric forms, equivalent JSON, different labels, numeric contradictions, negation, empty, long and over-limit input, conflicting critical values, different wording with the same meaning, three-worker outcomes, ambiguous agreement and infrastructure failure (`test_similarity.py`, `test_agreement.py`, `test_deterministic_checks.py`, `test_engine.py`); a no-network test; no-ML import and `pyproject.toml` scans (`test_config.py`); the calibration dataset shape and report arithmetic (`test_calibration_dataset.py`); and worker upload security (`test_assignment_capability.py`: token required, wrong or foreign token, replay, strict mode, reward to the token device).

### 8.2 Final gate results

| Check | Result |
|---|---|
| `bash tools/validate_all.sh` (isolated `git clone --shared` with the working tree overlaid, because of C-21; system `python`, `PATH=/usr/bin:/bin`) | **PASS.** Exit 0, 5 min 30 s. The generators rewrote files in the clone only, not in the working tree. Regenerate them in the commit that lands this work. |
| `python3 tools/validate_docs.py`, `validate_production_pack.py`, `validate_cursor_plan.py`, `validate_sql.py` (main tree) | **PASS.** |
| `tools/verify_vectors.py` with the backend virtualenv's `python` | **FAIL, pre-existing.** 504 errors ("production routing engine differs"). The same 504 errors occur on a clean `git archive` of `c1dd08e`. With the backend modules importable, the script compares the production engines; with the system `python` they are skipped. Routing code is unchanged here. |
| `python3 tests/e2e/result_verification.py` | **FAIL, pre-existing.** Re-run in this revision: the same `ResultServiceError` from the formal `results/intake.py` path, which this work does not touch (it failed identically at `c1dd08e` in the first revision). |

## 9. Limits of lexical comparison

Lexical comparison measures how much two texts **look alike** after normalization. It does not understand meaning. These are measured behaviors, not hopes:

| Situation | What the algorithm does |
|---|---|
| Different wording, same meaning ("Cats are mammals." / "A cat is a kind of mammal.") | Scores low. A **false disagreement**. Most paraphrases land below 850. |
| Same facts, one answer much longer | Usually below the threshold, though no conflict is found. Not rejected by a rule; rejected by the score. |
| One-word typo in a short sentence | Can fall below 850 (a short sentence loses a whole token). |
| Re-ordered sentence | Jaccard stays high but Levenshtein drops; often below the threshold. |
| Swapped roles or numbers ("Alice sent the payment to Bob." / "Bob sent it to Alice.", "3 items at 5 each" / "5 items at 3 each") | Every token and number is present on both sides, so no rule fires and the score is high. A **false agreement**. |
| Antonym or entity not in the lexicon ("open" / "shut", "penicillin" / "aspirin", "Paris" / "Berlin") | Not detected. Only the listed antonym stems are. |
| Implied negation ("closed every Sunday" against "opens on Sundays") | Not detected unless a listed word or negation marker appears. |
| Three workers that agree on a wrong answer | Consensus, by design (consensus is not correctness). |
| Persian | The same algorithm runs after Persian-specific folding. Paraphrase, inflection and compound-word spelling variation (the same word written with and without a zero-width non-joiner) are not handled; the second form becomes two tokens. |

Design consequences:

- The threshold and weights are **experimental**, are configurable, and are frozen into each session.
- A false agreement is the more dangerous error. The rule layer exists to catch the cheap, high-impact cases (numbers, units, dates, negation, labels, JSON values). It does not catch everything.
- The system errs toward **disagreement**: when texts are phrased differently, the task ends in `no_consensus` and the funds stay held, instead of agreeing on a guess.
- Tests marked `KNOWN LIMITATION` pin these behaviors so a change is noticed. They document behavior; they do not say it is correct.

## 10. Measurements

Source: `python tools/consensus_calibration.py` (artifact `artifacts/consensus/calibration-deterministic-2026-12-19.json`). The run used the shipped policy values, Python 3.13.14, Linux x86_64, 32 cores.

**What these numbers are.** Lexical agreement against **hand-written labels** on a **small synthetic set** (111 pairs: 95 free text, 6 classification, 10 structured JSON; 78 English, 31 Persian, 2 cross-lingual). The author wrote and labelled the pairs, and they are not production traffic. The figures are **not semantic accuracy** and are not a quality score. The pairs were extended from 46 to 111, and the rule layer was adjusted during this work (the time-of-day rule gained bare hours with am/pm after the benchmark exposed the gap), so the numbers are optimistic for the rules.

**Agreement against labels** (system "agrees" is the positive class):

| Slice | Pairs | False agreements | False disagreements | Precision | Recall |
|---|---:|---:|---:|---:|---:|
| All | 111 | 3 (4.8% of the 62 pairs that must not agree) | 34 (69.4% of the 49 that agree) | 0.83 | 0.31 |
| Free text | 95 | 3 | 34 | 0.75 | 0.21 |
| Classification | 6 | 0 | 0 | 1.00 | 1.00 |
| Structured JSON | 10 | 0 | 0 | 1.00 | 1.00 |

- **False agreements:** all three are role swaps (`en-adv-02`, `fa-adv-01`, `fa-adv-02`), the known limitation above. They are 3 of the 51 labelled contradictions.
- **False disagreements** (agreeing pairs the system rejected, by category): equivalent wording 6 of 6, paraphrase 7 of 7, extra non-conflicting detail 5 of 5, identical-but-wrong 3 of 3, cross-lingual 1 of 1, numeric equivalents 8 of 10, surface variants 3 of 8, re-ordered 1 of 3. Free-text recall of 0.21 is the headline limit of this approach.
- **Rule layer against the contradiction label:** 40 flagged, 11 missed (precision 0.93, recall 0.78). Missed: role swaps, unlisted antonyms and entity swaps (listed in `contradictionsMissedByRuleLayer`).
- **Without the rule layer** (lexical score only, at the policy point), the false agreement rate on free text rises from 5.8% to 13.5%.

**Threshold and weight sweep** (report only; policy values unchanged). At the policy point (weights 600/400, threshold 850) free text has false agreement 5.8% and false disagreement 79.1%. Lowering the threshold or shifting weight toward Jaccard cuts false disagreement (for example 46.5% at threshold 600) and raises false agreement (to 21.2%). The full grid and the five lowest-combined-error points are in `sweepSummary` and `sweepGridOrderedByFalseAgreement`. Moving a value is a reviewed policy change, and a dataset this small cannot justify one.

**Cost** (111 pairs, 20 repetitions, 2220 evaluations, one process):

| Measure | Result |
|---|---|
| Latency per pair evaluation | p50 0.096 ms, p95 0.163 ms, max 0.204 ms |
| CPU per evaluation (`process_time`) | 0.097 ms |
| Memory, worst pair (`tracemalloc` peak) | about 15 KB |
| Whole-process high-water mark (`ru_maxrss`) | 25.7 MiB (interpreter and imports included) |

**Scaling with response length** (synthetic English text, 5 repetitions; unlabelled, so no accuracy is claimed):

| Characters | Latency p50 (near-identical / unrelated) | `tracemalloc` peak |
|---:|---|---:|
| 200 | 0.31 ms / 0.32 ms | about 19 KB |
| 1000 | 1.6 ms / 1.6 ms | about 53 KB |
| 2500 | 4.9 ms / 4.9 ms | about 113 KB |
| 5000 | 13.1 ms / 13.1 ms | about 211 KB |
| 8000 | 30.4 ms / 31.6 ms | about 340 KB |
| 10000 (the limit) | 42.2 ms / 43.0 ms | about 420 KB |
| 10001 (over the limit) | rejected in under 1 ms with `COMPARISON_INPUT_TOO_LONG` | |

Growth is roughly quadratic in length but stays far under the 2000 ms time budget at the 10,000-character limit. The three pairs of a session cost under 0.2 s in the worst case.

## 11. Deployment and rollback

Each step requires explicit approval.

1. **Local development.** Done: automated tests.
2. **Database verification.** Done on a scratch PostgreSQL 18.7 (section 8). Repeat on the real stage database before enabling the flag there.
3. **Shadow evaluation.** In a dev or stage stack set `EDGEMINT_CONSENSUS_ENABLED=true` on api-gateway and worker-registry, use at least three phones signed in to different accounts, and keep settlement intent-only. Collect real reviewed responses to grow the labelled set before trusting any threshold.
4. **Testnet settlement verification.** Not applicable until a canonical-decision change creates a chain integration (C-24).
5. **Limited pilot, then production.** Requires approved financial policies, thresholds, security review and recovery tests.

**Rollback**

- Set `EDGEMINT_CONSENSUS_ENABLED=false`, or remove it (the default is off), and restart api-gateway and worker-registry.
- New tasks go back to the single-worker path immediately. Sessions already open keep their rows, and their reservations stay held for operator resolution.
- Migration 054 is additive and can stay in place.
- Capability tokens are backward compatible: phones post to whatever URL they are given.

## 12. Open financial policies and approvals required

1. Whether FIBON consensus settlement is in scope at all, given `token.enabled: false`, EUR money and excluded on-chain settlement (C-24).
2. Refund or hold policy for no consensus, execution failure and customer cancellation (currently `hold_pending_approval`).
3. A treasury ledger account and worker payout destination. Neither exists.
4. Reference-task funding and compensation (currently `unapproved`).
5. Threshold and weight approval, after the labelled set is grown with real reviewed responses.
6. Enforcing tokens on the legacy upload route (`EDGEMINT_ASSIGNMENT_CAPABILITY_REQUIRED=true`) once deployed phones are confirmed to upload through the URL they receive.
7. Applying migration 054 to a real database (done only on a scratch container).

## 13. Known limitations and risks

- **Lexical comparison** has a high false disagreement rate on free text and cannot detect role swaps, unlisted antonyms or entity swaps (section 9). The measured set is small, hand-labelled and synthetic.
- **Dev-path dependence:** the dev queue is in memory. Recovery restores unanswered pinned slots from the database, but a slot a phone is already running may be offered again (the second upload is ignored). `EDGEMINT_DEV_PIN_DEVICE_ID` prevents delivery to non-pinned phones.
- **Owner independence** relies on `account_principal_id`. Two accounts held by one person are not detected.
- **Availability and model readiness** are inferred from recent polling. There is no per-device task-type capability list.
- **Consensus tables have no row-level security**, like the other dev FIBON tables (C-08).
- **No domain events:** transitions are not published as CloudEvents through the outbox.
- **Legacy path:** an upload without a token still completes a legacy task (rewards withheld) unless strict mode is on.
- **Consensus is not correctness:** three workers agreeing on a wrong answer produce consensus by design.
- **Pre-existing failures** unrelated to this work: `tools/verify_vectors.py` with the backend modules importable (504 routing-vector differences), `src/backend/tests/dev/test_portal_api.py` (two API-key wait tests), and `tests/e2e/result_verification.py`.

## 14. Production readiness

**NOT READY.** Blocked by: financial policy approvals, the canonical-decision conflict C-24, threshold approval on real data, and the absence of any live phone test. The ML installation and model-download blockers from the first version no longer exist.

## 15. Addendum 2026-12-20: test logs, 100-task experiment, restart-safe queue

**Logs.** `consensus.event_log.log_event(level, component, event_code, message, **attrs)` writes one Python log line (logger `edgemint.consensus.events`) and one row in `public.consensus_events` (migration 055). A background thread drains a bounded queue (5000) in batches of 100 and never raises into the caller. Dropped events and failed writes are counted (`log_events_dropped`, `log_events_failed_writes`); the last 2000 events are also kept in memory. Attributes with forbidden keys (text, prompt, response, token, password and similar) are removed and the rest is bounded, so response text is not logged. Repeating conditions are rate-limited with `throttle_seconds`. Retention is 30 days. Operations endpoints list, summarize and purge events (filter by level, component, code, session, task, run, time).

**Experiment.** 100 cases: fact_word 25, arithmetic 20, quantity 10, yes_no 15, sentence 15, ordering 5, open_ended 10 (control group with no known answer). Start/Stop buttons are on the Consensus experiment page of the operations portal. Start grants test FIBON to the experiment workspace through the existing grant path (default workspace `DEV_WORKSPACE_STAGING`), then creates tasks while at most `maxOpenTasks` are open. Stop ends creation and cancels this run's tasks that no phone has received; running tasks finish. Auto-stop reasons: NO_ELIGIBLE_WORKERS (3 consecutive capacity failures), INSUFFICIENT_FUNDS, TASK_CREATE_FAILED (3), CONSENSUS_DISABLED, RUNNER_ERROR (10 tick errors, FAILED). Verdicts: correct_agreement, false_agreement, false_disagreement, disagreement_with_wrong_answer, expected_disagreement, unexpected_agreement, no_result. They compare lexically with a known answer; this is not semantic accuracy. Per-case results store a response preview of at most 160 characters. The dataset has no structured-JSON category because the shipped policy has no such task type. Dev stack only (`_experiment_dev_only`).

**Restart safety.** Portal task rows are the source of truth. The worker-registry rebuilds the in-memory queue at start-up and every 30 s through the api-gateway sync (`queue_recovery.decide` returns requeue, skip or input_lost). `summarizeOptions` and `inputUploadRequired` are now persisted on the task row so a restored task keeps its options. A task whose uploaded file did not survive a gateway restart fails with `INPUT_LOST_ON_RESTART` rather than running on sample text; a pending upload in a healthy process is not failed. Completing a task frees the phone for the next one (regression test).

**Files.** New: `database/sql/055_consensus_events.sql`, `consensus/event_log.py`, `operations/consensus_logs.py`, `operations/consensus_experiment_proxy.py`, `dev/consensus_experiment.py`, `dev/consensus_experiment_dataset.py`, `dev/consensus_experiment_api.py`, `dev/queue_recovery.py`, `ConsensusExperimentPage.vue` and its test, and tests `test_event_log.py`, `test_event_log_postgres.py`, `test_experiment_{dataset,runner,integration,gateway_api}.py`, `test_queue_recovery.py`, `tests/operations/test_consensus_experiment_api.py`. Modified: `consensus/{engine,agreement}.py`, `dev/{fixtures,worker_assignments,worker_task_inputs,assignment_bridge,dev_worker_api}.py`, `services/{api_gateway,operations,worker_registry}.py`, portal `api/client.js`, `components/AppShell.vue`, `router/index.js`, `tests/consensus/conftest.py`.

**Tests executed**

| Check | Config | Result |
|---|---|---|
| `pytest -q tests` | No DB | **PASS.** 1308 passed, 37 skipped (PostgreSQL-gated). |
| `pytest -q tests/consensus` | No DB | **PASS.** 343 passed, 14 skipped. |
| `pytest -q tests/consensus` | Fresh scratch PostgreSQL 18 (001-055 plus dev seed) | **PASS.** 357 passed, 0 skipped, run twice. |
| Migration 055 applied twice | Scratch PostgreSQL 18 | **PASS.** Idempotent. The column was renamed from `occurred_at_utc` to `occurred_at` because `tools/validate_sql.py` bans the former name. |
| `ruff check .`, `mypy edgemint` (291 files), `git diff --check` | | **PASS.** |
| `npm run lint:web`, `test:web` (38 passed), `build:web` | | **PASS.** |
| `tools/validate_sql.py` | | **PASS.** |
| `bash tools/validate_all.sh` | Main tree | **FAIL — CONFIRMED PRE-EXISTING.** Exit 1 only from `verify_vectors.py` (504). Other validators pass. |
| `tests/dev` with a database URL set | Fresh scratch PostgreSQL | **FAIL — CONFIRMED PRE-EXISTING** for 9 of the 11 baseline failures. See section 17. |
| 100-task run on real phones | | **NOT RUN.** |

**Known limitations**

- After a gateway restart, uploaded file inputs are not recoverable (the task fails with `INPUT_LOST_ON_RESTART`).
- After a registry restart its delivery ledger is empty, so Stop can cancel a task a phone is still running unless the session already has responses.
- A case cancelled outside the runner may be recorded as failed with its reason.
- Reading a task triggers the queue sync and can fail a lost-input task.
- Judging is lexical; open_ended cases have no expected answer.
- Migration 055 is not listed in `PACKAGE-MANIFEST.json` or `CHECKSUMS.sha256` (054 is not either); not applied to any real database.

## 16. Addendum 2026-12-20: pre-experiment hardening

**Baseline.** An isolated `git archive` of `c1dd08e` and the current tree both report `verify_vectors.py` **504** errors when backend modules are importable. The script prints the first 500 (`production routing engine differs`) and stops listing further lines. Routing code was not changed.

On a fresh scratch PostgreSQL 18 with the same migrations available to each tree and `database/seed/dev_mock_data.sql`:

| Suite | Baseline `c1dd08e` | Current tree |
|---|---|---|
| `tests/dev` + `tests/operations` with `EDGEMINT_DATABASE_URL` | 14 failed, 259 passed | 12 failed, 274 passed |

The shared failures are `test_account_audience.py::test_customer_portal_accepts_a_portal_session`, `test_customer_fibon_store.py::test_signup_workspace_gets_monthly_free_fibon_and_no_signup_grant`, three `test_fibonai_task_settlement.py` cases, two `test_fixtures.py` wallet cases, two `test_portal_chat_persistence.py` cases, and three `tests/operations/test_fibon_admin_endpoints.py` cases. These are pre-existing. Two `test_portal_api.py` API-key waits failed on the baseline and passed on the current tree in this run; they were already recorded as pre-existing timeout failures and were not modified here.

**Assignment leases.** `public.dev_assignment_leases` records queued, dispatched, acknowledged, running, completed, expired, cancelled and failed. The lease token is stored only as SHA-256. Registry start restores active leases. A restored owned assignment is offered again only to the same device. An owned lease with no device is not reassigned. Stop Experiment does not cancel a task whose lease is owned or uncertain. Recovery still never inserts a second row for an assignment id, and consensus slots remain A/B/C.

**Uploaded inputs.** `public.dev_task_input_blobs` stores the original bytes, SHA-256, workspace, size and a 7-day expiry. Recovery checks the hash and workspace. Logs record hash and size only. If recovery is impossible the task fails with `INPUT_LOST_ON_RESTART`. Sample text is not substituted.

**Experiment.** Start counts independent eligible owners with the same eligibility rules as dispatch. Fewer than three refuses Start with `NO_ELIGIBLE_WORKERS` and detail `No eligible workers connected`, before any grant, task or active run. The admin page shows that sentence. If the count stays below three for three ticks, the run stops the same way. `maxCases` can limit a pilot (10). Known-answer cases and the 10 open-ended controls are summarized separately. Report metrics include consensus success, expected-answer match, false consensus, false rejection, unresolved rate, mean and P95 latency, timeout rate, per-worker participation, duplicate assignments, and test-grant accounting. Duplicate settlement, restart-recovery success for a live run, and semantic accuracy are reported as unavailable.

**Tests executed**

| Check | Result |
|---|---|
| `pytest -q tests`, no database | **PASS.** 1321 passed, 39 skipped. |
| `tests/consensus` + experiment operations API, scratch PostgreSQL 18, migrations 001-056 | **PASS.** 385 passed, 0 skipped. |
| Migration 056 applied twice | **PASS.** Idempotent. |
| `ruff check .`, `mypy edgemint` (293 files), `git diff --check` | **PASS.** |
| `npm run lint:web`, `test:web` (39 passed), `build:web` | **PASS.** |
| `tools/validate_sql.py` | **PASS.** 57 migrations. |
| `bash tools/validate_all.sh` | **FAIL — CONFIRMED PRE-EXISTING.** Exit 1 from `verify_vectors.py` (504). Traceability SQL tables regenerated to 133. |
| Real-device 10-task pilot and 100-task experiment | **BLOCKED — No connected devices. NOT RUN.** |

**Not done.** No commit, push, deploy, real-database migration, real financial operation, or real-device experiment.

## 17. Continuation 2026-12-20: baseline `tests/dev` and remaining hardening

**Routing.** `tools/verify_vectors.py` remains **FAIL — CONFIRMED PRE-EXISTING**. Isolated `c1dd08e` and the current tree both report 504 errors when backend modules are importable. Routing logic was not changed and the validator was not suppressed.

**`tests/dev` with a database.** Fresh scratch PostgreSQL 18, each tree migrated with its own SQL files and seeded with `database/seed/dev_mock_data.sql`:

| Tree | Result |
|---|---|
| Isolated baseline `c1dd08e` | **11 failed**, 193 passed |
| Current tree | **9 failed**, 195 passed |

The 11 baseline failures:

1. `test_account_audience.py::test_customer_portal_accepts_a_portal_session`
2. `test_customer_fibon_store.py::test_signup_workspace_gets_monthly_free_fibon_and_no_signup_grant`
3. `test_fibonai_task_settlement.py::test_portal_task_reserves_fibonai_and_records_the_worker_reward`
4. `test_fibonai_task_settlement.py::test_admin_grant_funds_the_next_task_from_the_paid_wallet`
5. `test_fibonai_task_settlement.py::test_empty_balance_rejects_the_task`
6. `test_fixtures.py::test_portal_workspace_starts_with_the_monthly_free_fibon_only`
7. `test_fixtures.py::test_private_signup_workspace_starts_empty_and_ready`
8. `test_portal_api.py::test_api_key_submission_returns_the_task_result`
9. `test_portal_api.py::test_api_key_submission_returns_a_failed_task`
10. `test_portal_chat_persistence.py::test_chat_is_reloaded_after_the_process_forgets_it`
11. `test_portal_chat_persistence.py::test_a_failed_save_does_not_leave_the_chat_in_memory`

Items 1–7 and 10–11 also fail on the current tree. Items 8 and 9 failed on the baseline and passed on the current tree in this run. Those two API-key waits were already recorded as pre-existing timeout failures; they were not modified here.

**Hardening added in this continuation.** Start claims the single active-run row before any test-FIBON grant. A failed grant marks that run `failed` and leaves no active session. A reconnect before the third disconnect tick keeps the run going. Simulated-worker integration tests cover a refused Start with zero phones, late and duplicate uploads, and a registry restart that still has exactly three slots.

**Verification.** `pytest -q tests` no database: 1325 passed, 39 skipped. Consensus plus experiment operations API on scratch PostgreSQL 18 with migrations 001–056: 389 passed, 0 skipped. `ruff`, `mypy` (293 files), `git diff --check`, portal lint/test/build, and `validate_sql.py`: pass. Real-device verification: **BLOCKED — No connected devices**.

## 18. Final software acceptance audit (2026-12-20)

This audit re-checked the current tree. It did not start a real-device experiment.

| Requirement | Implementation | Test evidence | Verdict |
|---|---|---|---|
| Uploaded-input recovery after gateway restart | `durable_inputs.py`, `worker_task_inputs.input_manifest` restores a hash-checked copy; missing or corrupt input fails with `INPUT_LOST_ON_RESTART` and never uses sample text | `test_an_uploaded_file_survives_an_api_gateway_restart_when_the_durable_copy_is_intact`, `test_an_uploaded_file_lost_in_a_gateway_restart_fails_the_task_instead_of_running_a_sample`, `test_sql_input_store_round_trips_and_rejects_a_tampered_hash` | COMPLETE |
| Durable assignment and lease state after registry restart | `dev_assignment_leases` plus `restore_assignment_leases` | `test_a_claimed_assignment_keeps_its_lease_owner_after_the_queue_is_cleared`, `test_sql_lease_store_keeps_one_row_per_assignment` | COMPLETE |
| Stop safety for dispatched or running assignments | Stop skips delivered, owned, uncertain, or already answered tasks | `test_stop_does_not_cancel_a_task_whose_lease_is_still_owned`, `test_stop_cancels_tasks_no_phone_received_and_lets_delivered_ones_finish` | COMPLETE |
| Idempotent late and duplicate responses | Engine records late/duplicate events and keeps the first stored response | `test_late_and_duplicate_uploads_do_not_change_a_finished_experiment_case`, `test_duplicate_upload_of_a_recovered_slot_is_recorded_once`, `test_recovered_slots_complete_the_consensus_and_a_replayed_upload_is_ignored` | COMPLETE |
| No duplicate reward accounting or settlement | One settlement plan per session; runtime executor is intent-only; real settlement raises | `test_c18_duplicate_settlement_never_pays_twice`, `test_shipped_policy_is_disabled_three_workers_and_no_real_settlement` | COMPLETE |
| Exactly three slots after recovery | Recovery requeues persisted A/B/C only | `test_a_registry_restart_during_the_experiment_does_not_create_a_fourth_slot`, `test_recovery_is_idempotent_and_never_duplicates_a_queued_slot` | COMPLETE |
| Migration 056 idempotency | `CREATE TABLE IF NOT EXISTS` | Reapplied on scratch PostgreSQL 18; second apply emitted only `already exists, skipping` | COMPLETE |

**Experiment readiness.** Zero eligible workers refuses Start with `No eligible workers connected` and creates no grant, task, or active run (`test_start_with_no_simulated_workers_grants_nothing_and_creates_no_run`). Simulated workers are in-process test devices; they are not enrolled as production workers. Known-answer cases and open-ended controls are reported separately. Lexical agreement is not presented as semantic accuracy. The shipped policy has `enabled: false` and `enableRealTokenSettlement: false`.

**Automated evidence from this audit**

- Focused reliability and readiness tests, no database: 182 passed.
- Consensus suite plus experiment operations API, fresh scratch PostgreSQL 18, migrations 001–056: **389 passed, 0 skipped**.
- `tools/validate_sql.py`: passed, 57 migrations.
- `tools/validate_traceability.py`: passed. Generated SQL table count remains 133.
- Routing validation: **FAIL — CONFIRMED PRE-EXISTING**.
- Database-enabled `tests/dev`: baseline 11 failed; current tree 9 failed. Documented in section 17.

**Changed-file inventory** is the working tree against `c1dd08e`: consensus package, migrations 054–056, experiment runner and portal page, restart recovery, logs, plan/docs, and generated traceability. Nothing is committed.

**Remaining limitations.** A phone that still holds a slot may be offered the same assignment again after a registry restart; the second upload is ignored. Input recovery fails closed if the durable copy is missing or fails its hash. Judging is lexical. Migrations 054–056 are not on any real database and have no RLS. Live Docker restarts were not run.

**Real-device instructions, only after explicit approval and three eligible phones from different accounts.** Apply 054–056 to the dev database only. Enable consensus only on the dev gateway and registry. Keep real settlement off. Confirm the admin page does not show “No eligible workers connected”. Run a 10-task pilot (`maxCases=10`), then the 100-task experiment, and review the 10 open-ended controls separately. Do not treat lexical rates as semantic accuracy.

**Verdict.** Software implementation: COMPLETE. Automated consensus verification: PASS. Known baseline failures: DOCUMENTED. Real-device verification: BLOCKED — NO CONNECTED DEVICES. Ready for real-device experiment: YES, after devices and approval. Production readiness: NOT APPROVED.

