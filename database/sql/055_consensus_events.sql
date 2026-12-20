-- FibonAI consensus test logs and the 100-task experiment. Additive only.
-- consensus_events: structured log of every consensus, dispatch, upload and recovery decision.
-- Metadata only: scores, statuses, hashes, lengths and counts. Prompts and response text stay in
-- consensus_responses and are joined by session_id. Rows are purged after 30 days.
-- consensus_experiment_runs / consensus_experiment_cases: state of the admin-started ground-truth
-- run so that a restart of the api-gateway does not lose progress.

BEGIN;

CREATE TABLE IF NOT EXISTS public.consensus_events (
  id uuid NOT NULL DEFAULT uuidv7() PRIMARY KEY,
  occurred_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
  level varchar(8) NOT NULL,
  component varchar(24) NOT NULL,
  event_code varchar(96) NOT NULL,
  outcome varchar(8) NOT NULL DEFAULT 'none',
  session_id varchar(64) NULL,
  task_id varchar(128) NULL,
  assignment_id varchar(160) NULL,
  slot char(1) NULL,
  device_public_id varchar(128) NULL,
  run_id varchar(64) NULL,
  error_code varchar(96) NULL,
  message varchar(2000) NOT NULL,
  attributes_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  CONSTRAINT CK_consensus_events_level CHECK (level IN ('debug', 'info', 'warn', 'error', 'fatal')),
  CONSTRAINT CK_consensus_events_component CHECK (component IN (
    'engine', 'similarity', 'rules', 'validation', 'bridge', 'registry', 'upload', 'recovery',
    'runner', 'queue'
  )),
  CONSTRAINT CK_consensus_events_outcome CHECK (outcome IN ('success', 'failure', 'none')),
  CONSTRAINT CK_consensus_events_slot CHECK (slot IS NULL OR slot IN ('A', 'B', 'C')),
  CONSTRAINT CK_consensus_events_attributes CHECK (
    jsonb_typeof(attributes_json) = 'object' AND pg_column_size(attributes_json) <= 16384
  )
);

CREATE INDEX IF NOT EXISTS ix_consensus_events_occurred
  ON public.consensus_events (occurred_at DESC);

CREATE INDEX IF NOT EXISTS ix_consensus_events_session
  ON public.consensus_events (session_id, occurred_at DESC)
  WHERE session_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_consensus_events_level
  ON public.consensus_events (level, occurred_at DESC);

CREATE INDEX IF NOT EXISTS ix_consensus_events_run
  ON public.consensus_events (run_id, occurred_at DESC)
  WHERE run_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_consensus_events_code
  ON public.consensus_events (event_code, occurred_at DESC);

CREATE TABLE IF NOT EXISTS public.consensus_experiment_runs (
  run_id varchar(64) NOT NULL PRIMARY KEY,
  status varchar(16) NOT NULL,
  workspace_id uuid NOT NULL,
  dataset_sha256 char(64) NOT NULL,
  total_cases integer NOT NULL,
  max_open_tasks integer NOT NULL,
  config jsonb NOT NULL DEFAULT '{}'::jsonb,
  started_by varchar(128) NULL,
  stop_requested boolean NOT NULL DEFAULT false,
  reason_code varchar(64) NULL,
  created_at_utc timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at_utc timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
  finished_at_utc timestamptz NULL,
  CONSTRAINT CK_consensus_experiment_runs_status CHECK (status IN (
    'running', 'stopping', 'stopped', 'completed', 'failed', 'interrupted'
  )),
  CONSTRAINT CK_consensus_experiment_runs_counts CHECK (
    total_cases BETWEEN 1 AND 1000 AND max_open_tasks BETWEEN 1 AND 50
  )
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_consensus_experiment_runs_active
  ON public.consensus_experiment_runs ((true))
  WHERE status IN ('running', 'stopping');

CREATE TABLE IF NOT EXISTS public.consensus_experiment_cases (
  run_id varchar(64) NOT NULL,
  case_id varchar(32) NOT NULL,
  ordinal integer NOT NULL,
  category varchar(32) NOT NULL,
  expected_consensus varchar(16) NOT NULL,
  status varchar(16) NOT NULL DEFAULT 'pending',
  task_id varchar(128) NULL,
  session_id varchar(64) NULL,
  outcome varchar(32) NULL,
  result jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at_utc timestamptz NULL,
  decided_at_utc timestamptz NULL,
  PRIMARY KEY (run_id, case_id),
  CONSTRAINT FK_consensus_experiment_cases_run
    FOREIGN KEY (run_id) REFERENCES public.consensus_experiment_runs (run_id),
  CONSTRAINT CK_consensus_experiment_cases_status CHECK (status IN (
    'pending', 'created', 'decided', 'failed', 'cancelled'
  )),
  CONSTRAINT CK_consensus_experiment_cases_expected CHECK (expected_consensus IN ('agree', 'disagree'))
);

CREATE INDEX IF NOT EXISTS ix_consensus_experiment_cases_status
  ON public.consensus_experiment_cases (run_id, status);

COMMIT;
