-- 0036_sidequest_revisions.sql: versioned side-quest content revisions for
-- the Level 3 stage (register line 47 P1 / ADM-GAP-06D, "versioned content
-- package first" owner recommendation on file).
--
-- The structured side quest is an authoring artifact: organizers author a
-- draft revision in the console (or import a prepared content package),
-- preview it as participant and reviewer, and publish it with an audited
-- reason. Publishing copies the participant-visible slice into the Level 3
-- stage config (`sidequest` key), where the existing gate-checked workspace
-- entry delivers it; the revision row itself records the full content
-- (including the reviewer-facing rubric) as the immutable provenance record.
--
-- Immutability contract (enforced here, not only in handlers): a published
-- revision row is frozen. The ONLY UPDATE the database accepts is the
-- draft -> published transition; any other UPDATE of a published row, and any
-- DELETE of any row, is rejected by trigger. New corrections are new
-- revisions, mirroring the append-only ledger and event-config revision
-- conventions.
--
-- Scoring note: this table records authored CONTENT and its fingerprint. It
-- does not carry award units, weights or caps; the side-quest scoring path
-- stays sidequest.award_units + sidequest.cap_points_per_team_per_stage in
-- the frozen event config (docs/SCORING_MODEL.md section 4), unchanged.
--
-- Additive expand migration, forward-only: no existing table or column is
-- modified or removed. Applied by scripts/migrate.sh as pgadmin.
--
-- Grants follow the DB-5 post-0024 end state directly: app_api gets the
-- explicit DML quartet only (0024_app_api_grant_normalize revoked the
-- TRUNCATE/REFERENCES/TRIGGER surface that GRANT ALL would re-introduce
-- for this table, and test_seed_reset_safety.py pins the invariant), while
-- gt_admin/scheduler keep their full grants per the bootstrap grant model.
-- The DELETE grant exists only because 0024 normalizes to the DML quartet;
-- the immutability trigger below rejects every DELETE regardless of grant.

CREATE TABLE IF NOT EXISTS app.sidequest_revisions (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES app.tenants (id),
    event_id UUID NOT NULL REFERENCES app.events (id),
    stage_id UUID NOT NULL REFERENCES app.stages (id),
    version_no INTEGER NOT NULL CHECK (version_no >= 1),
    status VARCHAR(16) NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'published')),
    -- authored side-quest content (schema validated by app.sidequest before
    -- insert; the reviewer-facing rubric travels inside this document)
    content JSONB NOT NULL,
    -- sha256 over the canonical (sorted-key, compact) content document; the
    -- readiness gate recomputes it to detect drift or tampering between the
    -- published revision and the frozen stage-config copy
    content_fingerprint VARCHAR(80) NOT NULL,
    -- how the revision entered the console: authored in the editor or
    -- imported from a prepared versioned content package
    source VARCHAR(16) NOT NULL DEFAULT 'authored' CHECK (source IN ('authored', 'imported')),
    -- human reason recorded for the creating/publishing action (audit pair)
    reason TEXT NOT NULL,
    created_by UUID NOT NULL REFERENCES app.users (id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    published_by UUID REFERENCES app.users (id),
    published_at TIMESTAMPTZ,
    frozen_at TIMESTAMPTZ,
    UNIQUE (stage_id, version_no),
    -- a published revision must carry its publisher and freeze stamps
    CHECK (status = 'draft' OR (published_by IS NOT NULL AND published_at IS NOT NULL AND frozen_at IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS ix_app_sidequest_revisions_event_version
    ON app.sidequest_revisions (event_id, version_no DESC);

CREATE OR REPLACE FUNCTION app.sidequest_revision_immutability_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'sidequest_revisions is append-only: DELETE of revision % is rejected (new corrections are new revisions)', OLD.version_no;
    END IF;
    -- A published revision is frozen: nothing may change it afterwards.
    IF OLD.status = 'published' THEN
        RAISE EXCEPTION 'sidequest revision % is published and frozen: create a new revision instead', OLD.version_no;
    END IF;
    -- A draft row may be edited while draft and may transition to published
    -- exactly once; it may never go back to draft.
    IF NEW.status NOT IN ('draft', 'published') THEN
        RAISE EXCEPTION 'sidequest revision status must be draft or published';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_sidequest_revisions_immutable ON app.sidequest_revisions;
CREATE TRIGGER trg_sidequest_revisions_immutable
    BEFORE UPDATE OR DELETE ON app.sidequest_revisions
    FOR EACH ROW EXECUTE FUNCTION app.sidequest_revision_immutability_guard();

-- app_api holds DML only (F-D-06/07); 0024's schema-wide normalize predates this
-- table, so this explicit quartet (with the bootstrap default privileges) is the
-- grant of record. Do NOT widen to GRANT ALL: TRUNCATE/REFERENCES/TRIGGER on a
-- runtime table would fail the app_api grant tests in tests/test_seed_reset_safety.py.
GRANT SELECT, INSERT, UPDATE, DELETE ON app.sidequest_revisions TO app_api;
GRANT ALL PRIVILEGES ON app.sidequest_revisions TO gt_admin, scheduler;
