-- REM-036: audited runtime feature-flag overlay (operator kill switches).
-- Rows are written only by the admin + step-up flip endpoint
-- (POST /v1/admin/ops/flags/{name}); reads go through app.feature_flags
-- (module) with a short per-process TTL cache. The table stores the runtime
-- overlay only; the fail-closed ceiling stays in the environment
-- (FLAG_* settings), so a flip can disable a capability but never grant one.
CREATE TABLE IF NOT EXISTS app.feature_flags (
    name        TEXT PRIMARY KEY,
    enabled     BOOLEAN NOT NULL,
    reason      TEXT NOT NULL,
    changed_by  UUID,
    changed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ
);
-- changed_by deliberately carries NO FK to app.users: the seed/reset flow
-- clears users while the flag overlay persists, and the acting operator is
-- fully identified in the audit entry written with every flip.
COMMENT ON TABLE app.feature_flags IS 'REM-036: audited runtime kill switches; overlay AND env ceiling = effective';
GRANT SELECT, INSERT, UPDATE ON app.feature_flags TO app_api;
GRANT SELECT ON app.feature_flags TO scheduler;
