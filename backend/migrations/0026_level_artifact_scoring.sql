-- 0026_level_artifact_scoring.sql: score-ledger wiring for Level 3/4
-- artifact submissions (register P0 AUD-002, docs/V3_6_REMAINING_WORK.md).
--
-- kind='level_artifact' submissions (Levels 3 and 4) previously produced no
-- award claims and therefore no score-ledger entries: the level evaluator
-- opened a review item and returned, the accepted-review path paid only
-- already-claimed units, and the admin test-results endpoint rejected the
-- kind outright. An accepted artifact could be marked decided with zero
-- points. The fix keys artifact awards to the Level 3/4 repair-set tickets
-- (expansion spec 6.1): each ticket id becomes one award unit, claimed per
-- (stage, team, award_unit) by the existing claim_award_unit uniqueness path
-- and paid through the existing ledger components.
--
-- Two additive changes (forward-only expand; nothing is dropped or rewritten):
--
-- 1. gt.gt_bugs.ticket: the organizer manifest already carries a ticket id on
--    every planted bug; persisting it grounds the award-unit resolver in the
--    frozen challenge version. Nullable on purpose: a ticket id may map to
--    several bug rows (base points of a unit are the SUM), legacy fixtures
--    have no ticket, and no uniqueness is added across (version, ticket).
--
-- 2. app.submission_ticket_results: the Level 3 per-ticket functional-test
--    result record (DEVANSH spec 6.4). An aggregate test fraction alone
--    cannot tell whether the right repair ticket passed its discriminating
--    tests, so each recorded row keeps (tests_passed, tests_total) for one
--    ticket of one submission plus who recorded it and when. The row is
--    refreshed on re-recording (UNIQUE (submission_id, ticket)); the ledger
--    payment itself stays append-only and is paid at most once per
--    (submission, award unit, component) via the 0005 dedupe partial unique
--    index, computed from the fraction at first payment. `source` records how
--    the result was produced; the documented manual two-person protocol
--    writes 'manual_recording' (never an automated-execution claim).
--
-- Grants: new app-schema tables inherit the bootstrap scripts' ALTER DEFAULT
-- PRIVILEGES (DML quartet for app_api, see 0024), and the explicit grants
-- below keep databases provisioned without that default covered. The DML
-- quartet (not ALL) keeps the app_api TRUNCATE bypass closed (0024 /
-- test_seed_reset_safety); gt_admin/scheduler keep the wider grant set the
-- earlier scoring migrations give them.

ALTER TABLE gt.gt_bugs ADD COLUMN IF NOT EXISTS ticket VARCHAR(40);

CREATE TABLE IF NOT EXISTS app.submission_ticket_results (
    id UUID PRIMARY KEY,
    submission_id UUID NOT NULL REFERENCES app.submissions (id),
    ticket VARCHAR(40) NOT NULL,
    tests_passed INTEGER NOT NULL,
    tests_total INTEGER NOT NULL,
    recorded_by UUID REFERENCES app.users (id),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    source VARCHAR(20) NOT NULL DEFAULT 'manual_recording',
    UNIQUE (submission_id, ticket)
);

CREATE INDEX IF NOT EXISTS ix_app_submission_ticket_results_sub
    ON app.submission_ticket_results (submission_id);

GRANT SELECT, INSERT, UPDATE, DELETE ON app.submission_ticket_results TO app_api;
GRANT ALL ON app.submission_ticket_results TO gt_admin;
GRANT ALL ON app.submission_ticket_results TO scheduler;
