-- FibonAI fixed three-worker consensus. Additive only.
-- A session has at most three assignments: slot is limited to A, B and C and is
-- unique per session, and devices and owners are unique per session. Decisions,
-- settlement plans, responses and audit rows cannot be updated or deleted.
-- The frozen configuration snapshot must keep the three-worker MVP invariants.

BEGIN;

CREATE OR REPLACE FUNCTION public.consensus_reject_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  RAISE EXCEPTION 'CONSENSUS_RECORD_IMMUTABLE: %', TG_TABLE_NAME USING ERRCODE = '55000';
END;
$$;

CREATE SEQUENCE IF NOT EXISTS public.consensus_receipt_seq;

CREATE TABLE IF NOT EXISTS public.consensus_sessions (
  session_id varchar(64) NOT NULL PRIMARY KEY,
  task_id varchar(128) NOT NULL,
  workspace_id uuid NOT NULL,
  task_type varchar(128) NOT NULL,
  state varchar(40) NOT NULL,
  version integer NOT NULL,
  config_snapshot jsonb NOT NULL,
  config_sha256 char(64) NOT NULL,
  algorithm_version varchar(64) NOT NULL,
  payload_sha256 char(64) NOT NULL,
  correlation_id varchar(64) NOT NULL,
  is_reference boolean NOT NULL DEFAULT false,
  reference_task_id varchar(128),
  funds_reserved boolean NOT NULL DEFAULT false,
  selection_deadline_at_utc timestamptz NOT NULL,
  response_deadline_at_utc timestamptz,
  expires_at_utc timestamptz,
  evaluation_lease_until_utc timestamptz,
  inference_attempts integer NOT NULL DEFAULT 0,
  settlement_attempts integer NOT NULL DEFAULT 0,
  reason_code varchar(64),
  created_at_utc timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at_utc timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT UQ_consensus_sessions_task UNIQUE (task_id),
  CONSTRAINT CK_consensus_sessions_version CHECK (version >= 1),
  CONSTRAINT CK_consensus_sessions_attempts CHECK (
    inference_attempts BETWEEN 0 AND 5 AND settlement_attempts BETWEEN 0 AND 10
  ),
  CONSTRAINT CK_consensus_sessions_state CHECK (state IN (
    'created', 'awaiting_funds_reservation', 'funds_reserved', 'awaiting_eligible_workers',
    'dispatching', 'collecting_responses', 'validating_responses', 'evaluating_consensus',
    'consensus_reached', 'no_consensus', 'execution_failed', 'settlement_pending', 'settling',
    'settled', 'refund_pending', 'refunded', 'cancelled', 'failed'
  )),
  CONSTRAINT CK_consensus_sessions_snapshot_invariants CHECK (
    (config_snapshot->>'worker_count')::integer = 3
    AND (config_snapshot->>'maximum_worker_count')::integer = 3
    AND (config_snapshot->>'minimum_agreement_count')::integer = 2
    AND (config_snapshot->>'maximum_rounds')::integer = 1
    AND (config_snapshot->>'enable_worker_expansion')::boolean = false
    AND (config_snapshot->>'enable_worker_replacement')::boolean = false
    AND (config_snapshot->>'enable_real_token_settlement')::boolean = false
  )
);

CREATE INDEX IF NOT EXISTS ix_consensus_sessions_state
  ON public.consensus_sessions (state, updated_at_utc);

CREATE TABLE IF NOT EXISTS public.consensus_assignments (
  assignment_id varchar(160) NOT NULL PRIMARY KEY,
  session_id varchar(64) NOT NULL,
  slot char(1) NOT NULL,
  device_public_id varchar(128) NOT NULL,
  owner_principal_id uuid NOT NULL,
  dispatched_at_utc timestamptz NOT NULL,
  deadline_at_utc timestamptz NOT NULL,
  CONSTRAINT FK_consensus_assignments_session
    FOREIGN KEY (session_id) REFERENCES public.consensus_sessions (session_id),
  CONSTRAINT CK_consensus_assignments_slot CHECK (slot IN ('A', 'B', 'C')),
  CONSTRAINT UQ_consensus_assignments_slot UNIQUE (session_id, slot),
  CONSTRAINT UQ_consensus_assignments_device UNIQUE (session_id, device_public_id),
  CONSTRAINT UQ_consensus_assignments_owner UNIQUE (session_id, owner_principal_id)
);

CREATE TABLE IF NOT EXISTS public.consensus_responses (
  assignment_id varchar(160) NOT NULL PRIMARY KEY,
  session_id varchar(64) NOT NULL,
  slot char(1) NOT NULL,
  status varchar(32) NOT NULL,
  response_text text,
  structured_json text,
  response_sha256 char(64),
  received_at_utc timestamptz NOT NULL,
  receipt_sequence bigint NOT NULL,
  validation jsonb NOT NULL DEFAULT '{}'::jsonb,
  CONSTRAINT FK_consensus_responses_assignment
    FOREIGN KEY (assignment_id) REFERENCES public.consensus_assignments (assignment_id),
  CONSTRAINT FK_consensus_responses_session
    FOREIGN KEY (session_id) REFERENCES public.consensus_sessions (session_id),
  CONSTRAINT UQ_consensus_responses_slot UNIQUE (session_id, slot),
  CONSTRAINT CK_consensus_responses_status CHECK (status IN (
    'valid', 'invalid', 'timeout', 'execution_failure', 'infrastructure_failure'
  ))
);

CREATE TABLE IF NOT EXISTS public.consensus_response_events (
  id uuid NOT NULL DEFAULT uuidv7() PRIMARY KEY,
  session_id varchar(64) NOT NULL,
  assignment_id varchar(160) NOT NULL,
  kind varchar(16) NOT NULL,
  response_sha256 char(64),
  event_at_utc timestamptz NOT NULL,
  CONSTRAINT FK_consensus_response_events_session
    FOREIGN KEY (session_id) REFERENCES public.consensus_sessions (session_id),
  CONSTRAINT CK_consensus_response_events_kind CHECK (kind IN ('duplicate', 'late'))
);

CREATE TABLE IF NOT EXISTS public.consensus_pair_evaluations (
  session_id varchar(64) NOT NULL,
  pair char(2) NOT NULL,
  evaluation jsonb NOT NULL,
  recorded_at_utc timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (session_id, pair),
  CONSTRAINT FK_consensus_pairs_session
    FOREIGN KEY (session_id) REFERENCES public.consensus_sessions (session_id),
  CONSTRAINT CK_consensus_pairs_pair CHECK (pair IN ('AB', 'AC', 'BC'))
);

CREATE TABLE IF NOT EXISTS public.consensus_decisions (
  session_id varchar(64) NOT NULL PRIMARY KEY,
  outcome varchar(32) NOT NULL,
  ambiguous boolean NOT NULL,
  members jsonb NOT NULL,
  selected_slot char(1),
  selected_assignment_id varchar(160),
  selected_response_sha256 char(64),
  reason_code varchar(64) NOT NULL,
  algorithm_version varchar(64) NOT NULL,
  config_sha256 char(64) NOT NULL,
  model_versions jsonb NOT NULL,
  pair_summary jsonb NOT NULL,
  validation_summary jsonb NOT NULL,
  decided_at_utc timestamptz NOT NULL,
  CONSTRAINT FK_consensus_decisions_session
    FOREIGN KEY (session_id) REFERENCES public.consensus_sessions (session_id),
  CONSTRAINT CK_consensus_decisions_members CHECK (
    (outcome = 'full_consensus' AND jsonb_array_length(members) = 3 AND selected_slot IS NOT NULL)
    OR (outcome = 'majority_consensus' AND jsonb_array_length(members) = 2 AND selected_slot IS NOT NULL)
    OR (outcome = 'no_consensus' AND jsonb_array_length(members) = 0 AND selected_slot IS NULL)
  )
);

CREATE TABLE IF NOT EXISTS public.consensus_settlement_plans (
  settlement_id varchar(64) NOT NULL PRIMARY KEY,
  session_id varchar(64) NOT NULL,
  task_id varchar(128) NOT NULL,
  workspace_id uuid NOT NULL,
  outcome varchar(40) NOT NULL,
  policy varchar(40) NOT NULL,
  reserved_atomic bigint NOT NULL,
  lines jsonb NOT NULL,
  customer_release_atomic bigint NOT NULL,
  held_atomic bigint NOT NULL,
  plan_sha256 char(64) NOT NULL,
  created_at_utc timestamptz NOT NULL,
  CONSTRAINT FK_consensus_plans_session
    FOREIGN KEY (session_id) REFERENCES public.consensus_sessions (session_id),
  CONSTRAINT UQ_consensus_plans_session UNIQUE (session_id),
  CONSTRAINT CK_consensus_plans_amounts CHECK (
    reserved_atomic >= 0 AND customer_release_atomic >= 0 AND held_atomic >= 0
    AND customer_release_atomic + held_atomic <= reserved_atomic
  )
);

CREATE TABLE IF NOT EXISTS public.consensus_settlement_attempts (
  id uuid NOT NULL DEFAULT uuidv7() PRIMARY KEY,
  settlement_id varchar(64) NOT NULL,
  attempt integer NOT NULL,
  idempotency_key varchar(128) NOT NULL,
  executor varchar(64) NOT NULL,
  status varchar(40) NOT NULL,
  detail varchar(200),
  external_reference varchar(200),
  event_at_utc timestamptz NOT NULL,
  CONSTRAINT FK_consensus_attempts_plan
    FOREIGN KEY (settlement_id) REFERENCES public.consensus_settlement_plans (settlement_id),
  CONSTRAINT UQ_consensus_attempts_number UNIQUE (settlement_id, attempt),
  CONSTRAINT CK_consensus_attempts_number CHECK (attempt BETWEEN 1 AND 20)
);

CREATE TABLE IF NOT EXISTS public.consensus_state_transitions (
  id uuid NOT NULL DEFAULT uuidv7() PRIMARY KEY,
  session_id varchar(64) NOT NULL,
  from_state varchar(40),
  to_state varchar(40) NOT NULL,
  reason_code varchar(64),
  event_at_utc timestamptz NOT NULL,
  CONSTRAINT FK_consensus_transitions_session
    FOREIGN KEY (session_id) REFERENCES public.consensus_sessions (session_id)
);

CREATE INDEX IF NOT EXISTS ix_consensus_transitions_session
  ON public.consensus_state_transitions (session_id, event_at_utc);

CREATE TABLE IF NOT EXISTS public.consensus_reputation_events (
  id uuid NOT NULL DEFAULT uuidv7() PRIMARY KEY,
  session_id varchar(64) NOT NULL,
  device_public_id varchar(128) NOT NULL,
  owner_principal_id uuid,
  kind varchar(48) NOT NULL,
  is_reference boolean NOT NULL,
  detail jsonb NOT NULL,
  event_at_utc timestamptz NOT NULL,
  CONSTRAINT FK_consensus_reputation_session
    FOREIGN KEY (session_id) REFERENCES public.consensus_sessions (session_id),
  CONSTRAINT CK_consensus_reputation_not_fraud CHECK (kind NOT LIKE '%fraud%')
);

CREATE INDEX IF NOT EXISTS ix_consensus_reputation_device
  ON public.consensus_reputation_events (device_public_id, event_at_utc);

CREATE OR REPLACE FUNCTION public.consensus_pairs_before_decision()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM public.consensus_decisions WHERE session_id = NEW.session_id) THEN
    RAISE EXCEPTION 'CONSENSUS_DECISION_IMMUTABLE' USING ERRCODE = '55000';
  END IF;
  RETURN NEW;
END;
$$;

CREATE OR REPLACE TRIGGER trg_consensus_pairs_before_decision
  BEFORE INSERT OR UPDATE ON public.consensus_pair_evaluations
  FOR EACH ROW EXECUTE FUNCTION public.consensus_pairs_before_decision();

CREATE OR REPLACE TRIGGER trg_consensus_assignments_immutable
  BEFORE UPDATE OR DELETE ON public.consensus_assignments
  FOR EACH ROW EXECUTE FUNCTION public.consensus_reject_mutation();

CREATE OR REPLACE TRIGGER trg_consensus_responses_immutable
  BEFORE UPDATE OR DELETE ON public.consensus_responses
  FOR EACH ROW EXECUTE FUNCTION public.consensus_reject_mutation();

CREATE OR REPLACE TRIGGER trg_consensus_response_events_immutable
  BEFORE UPDATE OR DELETE ON public.consensus_response_events
  FOR EACH ROW EXECUTE FUNCTION public.consensus_reject_mutation();

CREATE OR REPLACE TRIGGER trg_consensus_decisions_immutable
  BEFORE UPDATE OR DELETE ON public.consensus_decisions
  FOR EACH ROW EXECUTE FUNCTION public.consensus_reject_mutation();

CREATE OR REPLACE TRIGGER trg_consensus_plans_immutable
  BEFORE UPDATE OR DELETE ON public.consensus_settlement_plans
  FOR EACH ROW EXECUTE FUNCTION public.consensus_reject_mutation();

CREATE OR REPLACE TRIGGER trg_consensus_attempts_immutable
  BEFORE UPDATE OR DELETE ON public.consensus_settlement_attempts
  FOR EACH ROW EXECUTE FUNCTION public.consensus_reject_mutation();

CREATE OR REPLACE TRIGGER trg_consensus_transitions_immutable
  BEFORE UPDATE OR DELETE ON public.consensus_state_transitions
  FOR EACH ROW EXECUTE FUNCTION public.consensus_reject_mutation();

CREATE OR REPLACE TRIGGER trg_consensus_reputation_immutable
  BEFORE UPDATE OR DELETE ON public.consensus_reputation_events
  FOR EACH ROW EXECUTE FUNCTION public.consensus_reject_mutation();

COMMENT ON COLUMN public.consensus_sessions.inference_attempts IS
  'Comparison attempts used by the session (bounded). The name is historical; no model runs on the backend.';
COMMENT ON COLUMN public.consensus_decisions.model_versions IS
  'Comparison descriptor frozen with the decision: lexical algorithm id, weights, threshold, normalization version. No ML model is recorded because none is used.';

COMMIT;
