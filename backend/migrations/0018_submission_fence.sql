-- 0018_submission_fence.sql: v3.6 §7.2 expand/contract migration. Adds the
-- workspace deadline-fence fields to the EXISTING immutable submission record.
-- The submission UUID/PK, its idempotency contract and the existing lock order
-- (stage row FOR UPDATE BEFORE workspace row FOR UPDATE, one clock_timestamp()
-- read) are unchanged; this only widens the record so the fence composes into
-- the same transaction (§7.2 pseudocode) instead of adding a second authority.
-- All new columns are NULLable: existing rows (classic bug reports, level
-- reports, uploaded artifacts) keep their identity and semantics untouched.

-- ===== expand: workspace / fence fields =====
ALTER TABLE app.submissions
    ADD COLUMN IF NOT EXISTS workspace_id UUID REFERENCES app.workspace_state (workspace_id);
-- Freeze epoch = the write_epoch captured BEFORE the fence advanced it (§8).
ALTER TABLE app.submissions
    ADD COLUMN IF NOT EXISTS freeze_epoch BIGINT;
-- Durable revision watermark: the workspace revision included in this artifact.
ALTER TABLE app.submissions
    ADD COLUMN IF NOT EXISTS revision_watermark BIGINT;
-- manual | automatic trigger, actor and request id (§8 audit fields).
ALTER TABLE app.submissions
    ADD COLUMN IF NOT EXISTS trigger_kind VARCHAR(12);
ALTER TABLE app.submissions
    ADD COLUMN IF NOT EXISTS trigger_actor_id UUID REFERENCES app.users (id);
ALTER TABLE app.submissions
    ADD COLUMN IF NOT EXISTS trigger_request_id VARCHAR(64);
-- Base challenge commit the materialized tree builds on (§8).
ALTER TABLE app.submissions
    ADD COLUMN IF NOT EXISTS base_commit TEXT;

-- ===== expand: materialization shell fields (§7.3 / §8) =====
-- The fence commits the immutable shell with materialization_state='materializing';
-- the idempotent materialization worker (separate component) drives 'frozen'.
ALTER TABLE app.submissions
    ADD COLUMN IF NOT EXISTS materialization_state VARCHAR(20) NOT NULL DEFAULT 'pending';
ALTER TABLE app.submissions
    ADD COLUMN IF NOT EXISTS frozen_at TIMESTAMPTZ;
ALTER TABLE app.submissions
    ADD COLUMN IF NOT EXISTS artifact_sha256 VARCHAR(64);
ALTER TABLE app.submissions
    ADD COLUMN IF NOT EXISTS artifact_tree_sha VARCHAR(80);
ALTER TABLE app.submissions
    ADD COLUMN IF NOT EXISTS artifact_git_commit VARCHAR(80);

-- ===== contract: constrain the widened values =====
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_submissions_trigger_kind') THEN
        ALTER TABLE app.submissions
            ADD CONSTRAINT ck_submissions_trigger_kind
            CHECK (trigger_kind IS NULL OR trigger_kind IN ('manual', 'auto'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_submissions_materialization_state') THEN
        ALTER TABLE app.submissions
            ADD CONSTRAINT ck_submissions_materialization_state
            CHECK (materialization_state IN ('pending', 'materializing', 'frozen', 'failed'));
    END IF;
END $$;

-- Unique final submission per (workspace_id, level_no) (§7.2 properties).
-- A workspace row is already unique per (event, team, level), so a partial
-- unique index on workspace_id enforces exactly one final submission per
-- workspace level without touching legacy rows (workspace_id NULL skips them).
CREATE UNIQUE INDEX IF NOT EXISTS uq_submissions_workspace_final
    ON app.submissions (workspace_id) WHERE workspace_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_submissions_materialization
    ON app.submissions (materialization_state) WHERE workspace_id IS NOT NULL;

-- No column-level grants are needed: ALTER TABLE keeps app.submissions'
-- existing grants (0001_init.sql) intact.
