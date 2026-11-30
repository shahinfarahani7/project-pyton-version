-- A phone links to the app account that signed in on it. Signing in with another app account
-- moves the link. The app account balance is the task credits of its linked devices plus
-- admin grants (app_fibon_grants, migration 051).

BEGIN;

ALTER TABLE public.worker_devices
  ADD COLUMN IF NOT EXISTS account_principal_id uuid NULL;

ALTER TABLE public.worker_devices
  ADD COLUMN IF NOT EXISTS account_linked_at_utc timestamptz NULL;

ALTER TABLE public.worker_devices
  ADD CONSTRAINT FK_worker_devices_account_principal
    FOREIGN KEY (account_principal_id) REFERENCES public.principals(id);

CREATE INDEX IF NOT EXISTS ix_worker_devices_account_principal
  ON public.worker_devices (account_principal_id)
  WHERE account_principal_id IS NOT NULL;

COMMIT;
