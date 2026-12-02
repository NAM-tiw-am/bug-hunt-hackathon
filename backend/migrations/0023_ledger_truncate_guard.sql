-- 0023_ledger_truncate_guard.sql
-- F-D-06/07 / DB-5: move the score-ledger append-only guarantee beyond the
-- row-level trigger. 0002 protects app.score_ledger_entries with a
-- BEFORE UPDATE OR DELETE ... FOR EACH ROW trigger, but PostgreSQL does not
-- fire row-level triggers for TRUNCATE, so any role holding TRUNCATE could
-- empty the ledger and bypass the invariant. This migration adds a
-- statement-level BEFORE TRUNCATE trigger (statement triggers DO fire for
-- TRUNCATE) plus its guard function.
--
-- Division of labor: the grants themselves stay in scripts/dev_db.sh and its
-- CI mirror scripts/ci_bootstrap_db.sh (migrations run as the owner, not as
-- the runtime roles). The runtime role app_api no longer holds TRUNCATE; this
-- trigger additionally blocks every session that does hold it - including
-- gt_admin/scheduler, which keep their full grants. The one documented bypass
-- is SET LOCAL session_replication_role = replica (superuser-only parameter)
-- on a privileged maintenance connection: backend/seed.py --reset uses it to
-- re-provision the ledger wholesale, and non-superuser roles cannot set it.
--
-- Forward-only and re-runnable: CREATE OR REPLACE for the function, and the
-- trigger is created only when absent (CREATE TRIGGER is not idempotent).

CREATE OR REPLACE FUNCTION app.reject_score_ledger_truncate()
RETURNS trigger
LANGUAGE plpgsql
AS $fn$
BEGIN
    RAISE EXCEPTION 'score ledger is append-only; TRUNCATE is rejected (a privileged reset bypasses this via session_replication_role=replica)'
        USING ERRCODE = '55000';
END;
$fn$;

DO $do$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgrelid = 'app.score_ledger_entries'::regclass
          AND tgname = 'trg_score_ledger_no_truncate'
          AND NOT tgisinternal
    ) THEN
        CREATE TRIGGER trg_score_ledger_no_truncate
        BEFORE TRUNCATE ON app.score_ledger_entries
        FOR EACH STATEMENT
        EXECUTE FUNCTION app.reject_score_ledger_truncate();
    END IF;
END;
$do$;
