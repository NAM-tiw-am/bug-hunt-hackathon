-- 0015_workspace_tables.sql: v3.6 §6.1 live team workspace document model.
-- Four tables exactly as specified (names and columns are mandatory):
--   workspace_state      - authority/convergence row (one per team + level)
--   workspace_revisions  - append-only full-document revisions (client_change_id UNIQUE)
--   workspace_receipts   - append-only exactly-once receipts (client_change_id PK)
--   workspace_snapshots  - immutable complete-file-map snapshots (revision 0 at creation)
-- Grants follow 0003_four_level_flow.sql. Append-only enforcement follows the
-- score_ledger pattern (REM-051): DB triggers reject UPDATE, and DELETE on
-- revisions only below the snapshot boundary (§6.5 rule 4).

-- ===== workspace_state =====
CREATE TABLE IF NOT EXISTS app.workspace_state (
    workspace_id     UUID PRIMARY KEY,
    event_id         UUID NOT NULL REFERENCES app.events (id),
    team_id          UUID NOT NULL REFERENCES app.teams (id),
    -- Levels 3-4 are the editable levels (spec 4); 1-2 stay read-only.
    level_no         INTEGER NOT NULL CHECK (level_no BETWEEN 1 AND 4),
    -- Membership revocation commits a new auth_version so stale leases fail (§6.2).
    auth_version     BIGINT NOT NULL DEFAULT 1,
    -- Monotonic deadline fence epoch (§7.1); advance = close writes.
    write_epoch      BIGINT NOT NULL DEFAULT 1 CHECK (write_epoch >= 1),
    -- open | materializing | frozen (§7.1)
    status           VARCHAR(20) NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'materializing', 'frozen')),
    -- Server-owned level deadline (§7.1): the only acceptance clock is
    -- PostgreSQL clock_timestamp() compared against this value.
    deadline         TIMESTAMPTZ,
    -- Team-visible convergence point and submission watermark (§6.1).
    revision         BIGINT NOT NULL DEFAULT 0 CHECK (revision >= 0),
    -- Current snapshot boundary; revisions <= snapshot_revision may be compacted (§6.5).
    snapshot_revision BIGINT NOT NULL DEFAULT 0 CHECK (snapshot_revision >= 0),
    -- Level continuity: the frozen Level 3 commit + artifact hash a Level 4
    -- workspace was initialized from (§7.4); empty for Level 3 workspaces.
    base_commit      TEXT NOT NULL DEFAULT '',
    base_artifact_hash VARCHAR(80) NOT NULL DEFAULT '',
    -- Canonical tree hash of the base manifest; the §7.4 startup check
    -- compares the revision-0 snapshot hash against this value and refuses
    -- to open on any mismatch.
    base_tree_hash   VARCHAR(64) NOT NULL DEFAULT '',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- One workspace per team per level; the identity is server-derived, so a
    -- client cannot select another team's workspace by changing an identifier.
    CONSTRAINT uq_workspace_event_team_level UNIQUE (event_id, team_id, level_no),
    -- The boundary never sits above the convergence point (§6.5).
    CONSTRAINT ck_workspace_revision_ge_snapshot CHECK (revision >= snapshot_revision)
);

-- ===== workspace_revisions (append-only) =====
CREATE TABLE IF NOT EXISTS app.workspace_revisions (
    workspace_id    UUID NOT NULL REFERENCES app.workspace_state (workspace_id),
    revision        BIGINT NOT NULL CHECK (revision >= 1),
    -- Idempotency key for exactly-once appends (§6.3 step 5).
    client_change_id UUID NOT NULL,
    -- The base the client built on; acceptance requires equality with the
    -- then-current revision (§6.3 step 4) and equals revision - 1 for accepted rows.
    base_revision   BIGINT NOT NULL CHECK (base_revision >= 0),
    actor_id        UUID NOT NULL REFERENCES app.users (id),
    -- Full-document bytes (complete file map), NOT a delta (§6.3 preamble).
    change_bytes    TEXT NOT NULL,
    change_hash     VARCHAR(64) NOT NULL,
    byte_length     BIGINT NOT NULL CHECK (byte_length >= 0),
    accepted_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (workspace_id, revision),
    UNIQUE (client_change_id)
);

-- ===== workspace_receipts (append-only) =====
CREATE TABLE IF NOT EXISTS app.workspace_receipts (
    client_change_id UUID PRIMARY KEY,
    workspace_id    UUID NOT NULL REFERENCES app.workspace_state (workspace_id),
    revision        BIGINT NOT NULL,
    actor_id        UUID NOT NULL REFERENCES app.users (id),
    change_hash     VARCHAR(64) NOT NULL,
    committed_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- Exactly-once: one receipt per appended revision (§6.3 step 6).
    UNIQUE (workspace_id, revision)
);

-- ===== workspace_snapshots =====
CREATE TABLE IF NOT EXISTS app.workspace_snapshots (
    snapshot_id      UUID PRIMARY KEY,
    workspace_id    UUID NOT NULL REFERENCES app.workspace_state (workspace_id),
    snapshot_revision BIGINT NOT NULL CHECK (snapshot_revision >= 0),
    -- Complete file map at snapshot_revision (canonical encoding, §6.5).
    state_bytes     TEXT NOT NULL,
    state_hash      VARCHAR(64) NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (workspace_id, snapshot_revision)
);

-- ===== indexes =====
CREATE INDEX IF NOT EXISTS ix_workspace_state_team ON app.workspace_state (team_id, level_no);
CREATE INDEX IF NOT EXISTS ix_workspace_revisions_change ON app.workspace_revisions (workspace_id, revision DESC);
CREATE INDEX IF NOT EXISTS ix_workspace_receipts_workspace ON app.workspace_receipts (workspace_id, committed_at);

-- ===== append-only enforcement (triggers) =====
CREATE OR REPLACE FUNCTION app.ws_revisions_append_only() RETURNS trigger AS $fn$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'workspace_revisions is append-only: UPDATE rejected';
    END IF;
    -- DELETE is allowed ONLY at or below the workspace snapshot boundary
    -- (§6.5 rule 4: the compactor never deletes a revision > snapshot_revision).
    IF TG_OP = 'DELETE' THEN
        IF OLD.revision > (SELECT snapshot_revision FROM app.workspace_state
                           WHERE workspace_id = OLD.workspace_id) THEN
            RAISE EXCEPTION 'workspace_revisions: delete above snapshot boundary rejected (revision=%, boundary=%)',
                OLD.revision, (SELECT snapshot_revision FROM app.workspace_state WHERE workspace_id = OLD.workspace_id);
        END IF;
    END IF;
    RETURN COALESCE(NEW, OLD);
END;
$fn$ LANGUAGE plpgsql;

CREATE TRIGGER ws_revisions_append_only
    BEFORE UPDATE OR DELETE ON app.workspace_revisions
    FOR EACH ROW EXECUTE FUNCTION app.ws_revisions_append_only();

CREATE OR REPLACE FUNCTION app.ws_receipts_append_only() RETURNS trigger AS $fn$
BEGIN
    RAISE EXCEPTION 'workspace_receipts is append-only: % rejected', TG_OP;
END;
$fn$ LANGUAGE plpgsql;

CREATE TRIGGER ws_receipts_append_only
    BEFORE UPDATE OR DELETE ON app.workspace_receipts
    FOR EACH ROW EXECUTE FUNCTION app.ws_receipts_append_only();

CREATE OR REPLACE FUNCTION app.ws_snapshots_immutable() RETURNS trigger AS $fn$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        RAISE EXCEPTION 'workspace_snapshots is immutable: UPDATE rejected';
    END IF;
    RETURN COALESCE(NEW, OLD);
END;
$fn$ LANGUAGE plpgsql;

CREATE TRIGGER ws_snapshots_immutable
    BEFORE UPDATE ON app.workspace_snapshots
    FOR EACH ROW EXECUTE FUNCTION app.ws_snapshots_immutable();

-- ===== grants (pattern of 0003_four_level_flow.sql / 0009_scoring_pipeline.sql) =====
GRANT ALL ON app.workspace_state, app.workspace_revisions, app.workspace_receipts, app.workspace_snapshots TO app_api;
GRANT ALL ON app.workspace_state, app.workspace_revisions, app.workspace_receipts, app.workspace_snapshots TO gt_admin;
GRANT ALL ON app.workspace_state, app.workspace_revisions, app.workspace_receipts, app.workspace_snapshots TO scheduler;
