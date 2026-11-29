-- REM-015/025: widen the artifact lifecycle status so storage helpers can
-- mark entries used/abandoned without violating the CHECK.
ALTER TABLE app.submission_artifacts DROP CONSTRAINT IF EXISTS submission_artifacts_status_check;
ALTER TABLE app.submission_artifacts ADD CONSTRAINT submission_artifacts_status_check CHECK (status IN ('staged','submitted','used','abandoned'));
