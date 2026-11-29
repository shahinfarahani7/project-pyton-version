-- Redeemed operations admin handoff codes. A code is a short-lived signed token; recording its
-- jti makes it single-use across the api-gateway and operations processes.

BEGIN;

CREATE TABLE IF NOT EXISTS public.operations_admin_handoff_redemptions (
  jti varchar(64) PRIMARY KEY,
  email varchar(254) NOT NULL,
  expires_at_utc timestamptz NOT NULL,
  redeemed_at_utc timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_operations_admin_handoff_redemptions_expiry
  ON public.operations_admin_handoff_redemptions (expires_at_utc);

COMMIT;
