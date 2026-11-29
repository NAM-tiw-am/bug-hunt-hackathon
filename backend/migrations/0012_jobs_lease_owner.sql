-- REM-021/070: track which worker holds a running lease so graceful shutdown
-- can requeue exactly its own jobs.
ALTER TABLE app.jobs ADD COLUMN IF NOT EXISTS lease_owner text;
COMMENT ON COLUMN app.jobs.lease_owner IS 'lease_owner: worker id of the current lease holder; NULL when pending';
