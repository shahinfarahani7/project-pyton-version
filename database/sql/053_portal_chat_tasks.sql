-- Portal chat history. The customer chat list used to live only in the api-gateway
-- process, so a restart dropped every previous conversation. The task row the
-- portal renders is stored here. File bytes stay in the input spool.

BEGIN;

CREATE TABLE IF NOT EXISTS public.portal_chat_tasks (
  workspace_id uuid NOT NULL,
  task_id varchar(128) NOT NULL,
  document jsonb NOT NULL,
  created_at_utc timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at_utc timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (workspace_id, task_id),
  CONSTRAINT FK_portal_chat_tasks_workspace
    FOREIGN KEY (workspace_id) REFERENCES public.workspaces(id)
);

CREATE INDEX IF NOT EXISTS ix_portal_chat_tasks_workspace_created
  ON public.portal_chat_tasks (workspace_id, created_at_utc DESC);

COMMIT;
