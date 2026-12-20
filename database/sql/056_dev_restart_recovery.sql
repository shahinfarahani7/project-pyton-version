-- Dev-path restart recovery. Additive only.
-- Uploaded task inputs and worker-registry assignment leases used to live only in process
-- memory (or /tmp). A gateway or registry restart then lost the bytes or the delivery ledger.
-- These tables keep a durable copy. Input bytes are never written to operational logs.
-- Assignment ids stay unique, so recovery cannot create a second copy of the same slot.

BEGIN;

CREATE TABLE IF NOT EXISTS public.dev_task_input_blobs (
  workspace_id uuid NOT NULL,
  task_id varchar(128) NOT NULL,
  sha256 char(64) NOT NULL,
  size_bytes bigint NOT NULL,
  content_type varchar(255) NOT NULL,
  file_name varchar(512) NOT NULL,
  content bytea NOT NULL,
  created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
  expires_at timestamptz NOT NULL,
  PRIMARY KEY (workspace_id, task_id),
  CONSTRAINT FK_dev_task_input_blobs_workspace
    FOREIGN KEY (workspace_id) REFERENCES public.workspaces (id),
  CONSTRAINT CK_dev_task_input_blobs_size CHECK (size_bytes >= 0 AND size_bytes <= 52428800),
  CONSTRAINT CK_dev_task_input_blobs_sha CHECK (sha256 ~ '^[0-9a-f]{64}$')
);

CREATE INDEX IF NOT EXISTS ix_dev_task_input_blobs_expires
  ON public.dev_task_input_blobs (expires_at);

CREATE TABLE IF NOT EXISTS public.dev_assignment_leases (
  assignment_id varchar(160) NOT NULL PRIMARY KEY,
  task_id varchar(128) NOT NULL,
  workspace_id uuid NULL,
  session_id varchar(64) NULL,
  slot char(1) NULL,
  device_public_id varchar(128) NULL,
  state varchar(16) NOT NULL,
  lease_token_sha256 char(64) NULL,
  fence_token integer NOT NULL DEFAULT 1,
  lease_expires_at timestamptz NULL,
  queued_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
  dispatched_at timestamptz NULL,
  acknowledged_at timestamptz NULL,
  started_at timestamptz NULL,
  completed_at timestamptz NULL,
  cancelled_at timestamptz NULL,
  expired_at timestamptz NULL,
  failed_at timestamptz NULL,
  error_code varchar(96) NULL,
  task_type varchar(128) NULL,
  payload_sha256 char(64) NULL,
  updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT CK_dev_assignment_leases_state CHECK (state IN (
    'queued', 'dispatched', 'acknowledged', 'running', 'completed', 'expired', 'cancelled', 'failed'
  )),
  CONSTRAINT CK_dev_assignment_leases_slot CHECK (slot IS NULL OR slot IN ('A', 'B', 'C')),
  CONSTRAINT CK_dev_assignment_leases_fence CHECK (fence_token >= 1)
);

CREATE INDEX IF NOT EXISTS ix_dev_assignment_leases_task
  ON public.dev_assignment_leases (task_id);

CREATE INDEX IF NOT EXISTS ix_dev_assignment_leases_state
  ON public.dev_assignment_leases (state, updated_at);

COMMIT;
