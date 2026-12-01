-- REM-045: artifact quota and lifecycle support.
-- Status: additive (expand only); no destructive change.
--
-- The staged -> used -> abandoned lifecycle (migration 0013 widened the status
-- CHECK) needs two lookup paths that the existing indexes do not cover:
--   * per-team quota at upload time sums non-abandoned bytes for every member
--     of a team within one event;
--   * the cleanup job scans staged rows whose level window has closed.
-- Both filter on (event_id, status); the existing owner index stays for the
-- per-participant list surface.

CREATE INDEX IF NOT EXISTS ix_app_submission_artifacts_event_status
    ON app.submission_artifacts (event_id, status);