-- 0024_app_api_grant_normalize.sql
-- F-D-06/07 / DB-5: normalize app_api grants after every migration has run.
--
-- The bootstrap scripts (scripts/dev_db.sh, scripts/ci_bootstrap_db.sh) narrow
-- app_api to the explicit DML quartet, but they run BEFORE scripts/migrate.sh,
-- and several migration files carry their own GRANT ALL ... TO app_api for the
-- tables they create (0003 repo tables, 0009 scoring pipeline, 0015 incidents,
-- 0017 workspace, 0019 execution). On a freshly provisioned database those
-- grants run after the bootstrap and re-introduce TRUNCATE (with REFERENCES
-- and TRIGGER) on exactly those tables, which is the bypass this work removes
-- and what tests/test_seed_reset_safety.py asserts against. This migration
-- runs after all of them, so the end state holds regardless of order.
--
-- Future tables are already covered: the bootstrap scripts' ALTER DEFAULT
-- PRIVILEGES (same owner role that runs migrations) grant app_api the DML
-- quartet on new tables, so only migration-explicit grants need this cleanup.
--
-- Forward-only and re-runnable: REVOKE/GRANT are idempotent, no data is
-- touched, and gt_admin/scheduler keep their existing surface (the ledger's
-- statement-level trigger from 0023 guards the append-only invariant for
-- privileged roles too).

REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA app FROM app_api;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA app TO app_api;

-- ALL on sequences means exactly USAGE/SELECT/UPDATE; keep that set so the
-- runtime role can still draw sequence values (app/audit.py uses nextval).
REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA app FROM app_api;
GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA app TO app_api;
