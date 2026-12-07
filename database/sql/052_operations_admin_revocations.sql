-- An admin removed from the operations console stays removed even when the address is still
-- listed in EDGEMINT_OPERATIONS_ADMIN_EMAILS. Adding the email again deletes this row.

BEGIN;

CREATE TABLE IF NOT EXISTS public.operations_admin_revocations (
  email varchar(254) PRIMARY KEY,
  revoked_by varchar(254) NOT NULL,
  revoked_at_utc timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

COMMIT;
