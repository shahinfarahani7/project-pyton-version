-- Worker app diagnostic events (lifecycle, success/failure, crashes) uploaded in batches by the
-- phone. Metadata only: task content, prompts, model output, tokens and emails are never stored.
-- Rows are purged after 30 days by the worker-registry retention job.

BEGIN;

CREATE TABLE IF NOT EXISTS public.worker_app_events (
  id uuid NOT NULL DEFAULT uuidv7() PRIMARY KEY,
  worker_device_id uuid NOT NULL,
  client_event_id varchar(64) NOT NULL,
  client_sequence bigint NOT NULL,
  app_version varchar(32) NULL,
  event_at_utc timestamptz NOT NULL,
  received_at_utc timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
  level varchar(8) NOT NULL,
  phase varchar(32) NOT NULL,
  event_code varchar(96) NULL,
  outcome varchar(8) NOT NULL DEFAULT 'none',
  message varchar(2000) NOT NULL,
  error_type varchar(128) NULL,
  error_code varchar(96) NULL,
  stack_trace varchar(16384) NULL,
  assignment_id varchar(64) NULL,
  task_type varchar(64) NULL,
  duration_ms bigint NULL,
  attributes_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  CONSTRAINT FK_worker_app_events_device
    FOREIGN KEY(worker_device_id) REFERENCES public.worker_devices(id) ON DELETE CASCADE,
  CONSTRAINT UQ_worker_app_events_client_event UNIQUE (worker_device_id, client_event_id),
  CONSTRAINT CK_worker_app_events_level CHECK (level IN ('debug', 'info', 'warn', 'error', 'fatal')),
  CONSTRAINT CK_worker_app_events_outcome CHECK (outcome IN ('success', 'failure', 'none')),
  CONSTRAINT CK_worker_app_events_sequence CHECK (client_sequence >= 0),
  CONSTRAINT CK_worker_app_events_duration CHECK (duration_ms IS NULL OR duration_ms >= 0),
  CONSTRAINT CK_worker_app_events_attributes CHECK (
    jsonb_typeof(attributes_json) = 'object' AND pg_column_size(attributes_json) <= 8192
  )
);

CREATE INDEX IF NOT EXISTS ix_worker_app_events_event_at
  ON public.worker_app_events (event_at_utc DESC);

CREATE INDEX IF NOT EXISTS ix_worker_app_events_device_event_at
  ON public.worker_app_events (worker_device_id, event_at_utc DESC);

CREATE INDEX IF NOT EXISTS ix_worker_app_events_error_code
  ON public.worker_app_events (error_code, event_at_utc DESC)
  WHERE error_code IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_worker_app_events_event_code
  ON public.worker_app_events (event_code, event_at_utc DESC)
  WHERE event_code IS NOT NULL;

COMMIT;
