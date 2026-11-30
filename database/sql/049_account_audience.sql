-- Local email accounts belong to exactly one client: the worker app ('app') or the
-- customer portal ('portal'). An email registered for one client cannot sign in to the other.
-- dev_local_accounts was created lazily by the api-gateway; it is now owned by migrations.
-- Every account that existed before this migration was created from the worker app, so the
-- backfill marks those rows 'app'.

BEGIN;

CREATE TABLE IF NOT EXISTS public.dev_local_accounts (
  email varchar(254) PRIMARY KEY,
  principal_id uuid NOT NULL REFERENCES public.principals(id),
  workspace_id uuid NOT NULL,
  password_hash bytea NOT NULL
);

ALTER TABLE public.dev_local_accounts
  ADD COLUMN IF NOT EXISTS audience varchar(8) NULL;

UPDATE public.dev_local_accounts SET audience = 'app' WHERE audience IS NULL;

ALTER TABLE public.dev_local_accounts
  ALTER COLUMN audience SET NOT NULL;

ALTER TABLE public.dev_local_accounts
  ADD CONSTRAINT CK_dev_local_accounts_audience CHECK (audience IN ('app', 'portal'));

CREATE INDEX IF NOT EXISTS ix_dev_local_accounts_principal
  ON public.dev_local_accounts (principal_id);

CREATE INDEX IF NOT EXISTS ix_dev_local_accounts_audience
  ON public.dev_local_accounts (audience);

-- NULL marks sessions issued before this migration; access checks then use the account audience.
ALTER TABLE public.browser_sessions
  ADD COLUMN IF NOT EXISTS audience varchar(8) NULL;

ALTER TABLE public.browser_sessions
  ADD CONSTRAINT CK_browser_sessions_audience CHECK (audience IS NULL OR audience IN ('app', 'portal'));

COMMIT;
