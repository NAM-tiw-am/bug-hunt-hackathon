-- 0029_level_ticket_results.sql: per-ticket functional test outcomes for
-- Level 3/4 artifact submissions (AUD-002, decision packet Q1/Q4).
--
-- Numbering note: this file was 0023 on the feature branch, renumbered to
-- 0025 when upstream main landed 0023_ledger_truncate_guard and
-- 0024_app_api_grant_normalize, to 0026 when upstream's
-- 0025_event_scoped_flow_uniqueness took the 0025 slot, and now to 0029
-- because upstream main took 0026 (level_artifact_scoring), 0027
-- (submission_ticket_result_bounds) and 0028 (audit_action_prefix_index)
-- from separately merged PRs. The migration is idempotent (CREATE TABLE IF
-- NOT EXISTS, CREATE INDEX IF NOT EXISTS, plain GRANTs), so a dev database
-- that already recorded an earlier-named file re-applies this one as a
-- no-op.
--
-- L3/L4 scoring needs ticket-scoped test outcomes: an aggregate fraction
-- cannot tell whether the right repair ticket passed its discriminating
-- hidden tests (spec 6.4). The organizer records one row per
-- (stage, team, ticket, level); the evaluator and the test-results
-- convergence job both pay the functional_test component for a ticket from
-- these rows, so the table is the queryable source of truth for per-ticket
-- fractions (never client-supplied aggregates).
--
-- Additive expand migration, forward-only: no existing table or column is
-- modified or removed. Applied by scripts/migrate.sh as pgadmin.
--
-- Grants follow the DB-5 post-0024 end state directly: app_api gets the
-- explicit DML quartet only (0024_app_api_grant_normalize revoked the
-- TRUNCATE/REFERENCES/TRIGGER surface that GRANT ALL would re-introduce
-- for this table, and test_seed_reset_safety.py pins the invariant), while
-- gt_admin/scheduler keep their full grants per the bootstrap grant model.

CREATE TABLE IF NOT EXISTS app.level_ticket_results (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL,
    event_id UUID NOT NULL REFERENCES app.events (id),
    stage_id UUID NOT NULL REFERENCES app.stages (id),
    team_id UUID NOT NULL REFERENCES app.teams (id),
    submission_id UUID NOT NULL REFERENCES app.submissions (id),
    level_no INTEGER NOT NULL CHECK (level_no IN (3, 4)),
    ticket_id VARCHAR(64) NOT NULL,
    tests_passed INTEGER NOT NULL CHECK (tests_passed >= 0),
    tests_total INTEGER NOT NULL CHECK (tests_total > 0),
    CHECK (tests_passed <= tests_total),
    recorded_by UUID NOT NULL REFERENCES app.users (id),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (stage_id, team_id, ticket_id, level_no),
    FOREIGN KEY (tenant_id) REFERENCES app.tenants (id)
);

CREATE INDEX IF NOT EXISTS ix_app_level_ticket_results_submission_id ON app.level_ticket_results (submission_id);
-- No separate (stage_id, team_id) index: the UNIQUE constraint index
-- level_ticket_results_stage_id_team_id_ticket_id_level_no_key covers
-- (stage_id, team_id, ticket_id, level_no), so its leftmost prefix already
-- serves every stage+team lookup (PDF-NIT-2; the standalone ix_..._stage_team
-- was redundant and was dropped from this file before the event).

-- app_api holds DML only (F-D-06/07); 0024's schema-wide normalize predates this
-- table, so this explicit quartet (with the bootstrap default privileges) is the
-- grant of record. Do NOT widen to GRANT ALL: TRUNCATE/REFERENCES/TRIGGER on a
-- runtime table would fail the app_api grant tests in tests/test_seed_reset_safety.py.
GRANT SELECT, INSERT, UPDATE, DELETE ON app.level_ticket_results TO app_api;
GRANT ALL ON app.level_ticket_results TO gt_admin;
GRANT ALL ON app.level_ticket_results TO scheduler;
