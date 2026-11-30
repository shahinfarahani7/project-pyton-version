-- Customer-portal FIBON credit in Postgres (previously an in-memory book in the api-gateway).
-- All amounts are integers: FIBON in atomic units (1 FIBON = 10000), USD in micro-USD.
-- Each workspace has two wallets: 'free_monthly' (refilled each month, unused balance expires)
-- and 'paid' (Stripe purchases and admin grants, never expires). Tasks draw free first.

BEGIN;

CREATE TABLE IF NOT EXISTS public.customer_fibon_wallets (
  id uuid NOT NULL DEFAULT uuidv7() PRIMARY KEY,
  workspace_id uuid NOT NULL,
  kind varchar(16) NOT NULL,
  available_atomic bigint NOT NULL DEFAULT 0,
  reserved_atomic bigint NOT NULL DEFAULT 0,
  spent_atomic bigint NOT NULL DEFAULT 0,
  expired_atomic bigint NOT NULL DEFAULT 0,
  funded_atomic bigint NOT NULL DEFAULT 0,
  period_month char(7) NULL,
  created_at_utc timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at_utc timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT FK_customer_fibon_wallets_workspace
    FOREIGN KEY (workspace_id) REFERENCES public.workspaces(id),
  CONSTRAINT UQ_customer_fibon_wallets_kind UNIQUE (workspace_id, kind),
  CONSTRAINT CK_customer_fibon_wallets_kind CHECK (kind IN ('free_monthly', 'paid')),
  CONSTRAINT CK_customer_fibon_wallets_non_negative CHECK (
    available_atomic >= 0 AND reserved_atomic >= 0 AND spent_atomic >= 0
    AND expired_atomic >= 0 AND funded_atomic >= 0
  ),
  CONSTRAINT CK_customer_fibon_wallets_balanced CHECK (
    available_atomic + reserved_atomic + spent_atomic + expired_atomic = funded_atomic
  ),
  CONSTRAINT CK_customer_fibon_wallets_period CHECK (
    period_month IS NULL OR period_month ~ '^[0-9]{4}-[0-9]{2}$'
  )
);

-- Double entry: every row moves one positive amount from a debit account to a credit account.
CREATE TABLE IF NOT EXISTS public.customer_fibon_journal (
  id uuid NOT NULL DEFAULT uuidv7() PRIMARY KEY,
  workspace_id uuid NOT NULL,
  entry_kind varchar(16) NOT NULL,
  debit_account varchar(96) NOT NULL,
  credit_account varchar(96) NOT NULL,
  amount_atomic bigint NOT NULL,
  task_id varchar(128) NULL,
  source varchar(64) NULL,
  created_at_utc timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT FK_customer_fibon_journal_workspace
    FOREIGN KEY (workspace_id) REFERENCES public.workspaces(id),
  CONSTRAINT CK_customer_fibon_journal_kind CHECK (
    entry_kind IN ('fund', 'reserve', 'spend', 'release', 'expire')
  ),
  CONSTRAINT CK_customer_fibon_journal_amount CHECK (amount_atomic > 0),
  CONSTRAINT CK_customer_fibon_journal_accounts CHECK (debit_account <> credit_account)
);

CREATE INDEX IF NOT EXISTS ix_customer_fibon_journal_workspace
  ON public.customer_fibon_journal (workspace_id, created_at_utc DESC);

-- One hold per task. Price and reward are the values in force when the task was created.
CREATE TABLE IF NOT EXISTS public.customer_fibon_reservations (
  task_id varchar(128) PRIMARY KEY,
  workspace_id uuid NOT NULL,
  difficulty_grade integer NOT NULL,
  charge_atomic bigint NOT NULL,
  worker_reward_atomic bigint NOT NULL,
  treasury_atomic bigint NOT NULL,
  free_atomic bigint NOT NULL,
  paid_atomic bigint NOT NULL,
  free_period_month char(7) NULL,
  status varchar(16) NOT NULL DEFAULT 'reserved',
  created_at_utc timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
  settled_at_utc timestamptz NULL,
  CONSTRAINT FK_customer_fibon_reservations_workspace
    FOREIGN KEY (workspace_id) REFERENCES public.workspaces(id),
  CONSTRAINT CK_customer_fibon_reservations_grade CHECK (difficulty_grade >= 1),
  CONSTRAINT CK_customer_fibon_reservations_amounts CHECK (
    charge_atomic >= 0 AND worker_reward_atomic >= 0 AND treasury_atomic >= 0
    AND free_atomic >= 0 AND paid_atomic >= 0
  ),
  CONSTRAINT CK_customer_fibon_reservations_split CHECK (
    worker_reward_atomic + treasury_atomic = charge_atomic
  ),
  CONSTRAINT CK_customer_fibon_reservations_draw CHECK (free_atomic + paid_atomic = charge_atomic),
  CONSTRAINT CK_customer_fibon_reservations_status CHECK (status IN ('reserved', 'spent', 'released'))
);

CREATE INDEX IF NOT EXISTS ix_customer_fibon_reservations_workspace
  ON public.customer_fibon_reservations (workspace_id, created_at_utc DESC);

-- Admin grants to a portal workspace (credited to the paid wallet).
CREATE TABLE IF NOT EXISTS public.customer_fibon_grants (
  id uuid NOT NULL DEFAULT uuidv7() PRIMARY KEY,
  workspace_id uuid NOT NULL,
  amount_atomic bigint NOT NULL,
  reason varchar(500) NOT NULL,
  granted_by varchar(254) NOT NULL,
  idempotency_key varchar(128) NOT NULL,
  created_at_utc timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT FK_customer_fibon_grants_workspace
    FOREIGN KEY (workspace_id) REFERENCES public.workspaces(id),
  CONSTRAINT UQ_customer_fibon_grants_idempotency UNIQUE (idempotency_key),
  CONSTRAINT CK_customer_fibon_grants_amount CHECK (amount_atomic > 0)
);

-- Stripe Checkout purchases. The FIBON price is snapshotted when the session is created.
CREATE TABLE IF NOT EXISTS public.customer_fibon_purchases (
  id uuid NOT NULL DEFAULT uuidv7() PRIMARY KEY,
  workspace_id uuid NOT NULL,
  principal_id uuid NOT NULL,
  stripe_session_id varchar(255) NULL,
  checkout_url varchar(2048) NULL,
  amount_micro_usd bigint NOT NULL,
  price_micro_usd_per_fibon bigint NOT NULL,
  fibon_atomic bigint NOT NULL,
  status varchar(16) NOT NULL DEFAULT 'pending',
  idempotency_key varchar(128) NOT NULL,
  created_at_utc timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
  paid_at_utc timestamptz NULL,
  CONSTRAINT FK_customer_fibon_purchases_workspace
    FOREIGN KEY (workspace_id) REFERENCES public.workspaces(id),
  CONSTRAINT UQ_customer_fibon_purchases_session UNIQUE (stripe_session_id),
  CONSTRAINT UQ_customer_fibon_purchases_idempotency UNIQUE (workspace_id, idempotency_key),
  CONSTRAINT CK_customer_fibon_purchases_amounts CHECK (
    amount_micro_usd > 0 AND price_micro_usd_per_fibon > 0 AND fibon_atomic > 0
  ),
  CONSTRAINT CK_customer_fibon_purchases_status CHECK (status IN ('pending', 'paid', 'failed'))
);

CREATE INDEX IF NOT EXISTS ix_customer_fibon_purchases_workspace
  ON public.customer_fibon_purchases (workspace_id, created_at_utc DESC);

-- Admin grants to an app (worker) account.
CREATE TABLE IF NOT EXISTS public.app_fibon_grants (
  id uuid NOT NULL DEFAULT uuidv7() PRIMARY KEY,
  account_principal_id uuid NOT NULL,
  amount_atomic bigint NOT NULL,
  reason varchar(500) NOT NULL,
  granted_by varchar(254) NOT NULL,
  idempotency_key varchar(128) NOT NULL,
  created_at_utc timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT FK_app_fibon_grants_principal
    FOREIGN KEY (account_principal_id) REFERENCES public.principals(id),
  CONSTRAINT UQ_app_fibon_grants_idempotency UNIQUE (idempotency_key),
  CONSTRAINT CK_app_fibon_grants_amount CHECK (amount_atomic > 0)
);

CREATE INDEX IF NOT EXISTS ix_app_fibon_grants_principal
  ON public.app_fibon_grants (account_principal_id);

-- Admin-editable platform settings. Secrets are stored Fernet-encrypted inside value_json.
CREATE TABLE IF NOT EXISTS public.platform_settings (
  key varchar(64) PRIMARY KEY,
  value_json jsonb NOT NULL,
  updated_by varchar(254) NOT NULL,
  updated_at_utc timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Append-only change history. Secret changes are recorded as {"changed": true} without values.
CREATE TABLE IF NOT EXISTS public.platform_settings_history (
  id uuid NOT NULL DEFAULT uuidv7() PRIMARY KEY,
  key varchar(64) NOT NULL,
  old_value_json jsonb NULL,
  new_value_json jsonb NULL,
  changed_by varchar(254) NOT NULL,
  changed_at_utc timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_platform_settings_history_key
  ON public.platform_settings_history (key, changed_at_utc DESC);

COMMIT;
