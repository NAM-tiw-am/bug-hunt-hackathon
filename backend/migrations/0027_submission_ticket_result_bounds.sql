-- 0027_submission_ticket_result_bounds.sql: domain CHECK constraints for the
-- per-ticket functional-test result record (0026 follow-up).
--
-- app.submission_ticket_results stores (tests_passed, tests_total) as bare
-- INTEGERs: the API endpoint and the queue handler both validate before
-- writing, but any writer that skips that validation could persist
-- tests_total = 0 (a division-by-zero fraction at payment time) or
-- tests_passed > tests_total (a fraction above 1 that overpays the
-- functional_test component). The storage layer is the last line of defense:
-- the table now rejects such rows outright.
--
-- Forward-only, expand-only (no existing row is deleted or rewritten): the
-- constraints are additive named CHECKs; rows written only through the
-- validated endpoint/handler paths cannot violate them. Reversibility is a
-- plain forward fix if ever needed —
--   ALTER TABLE app.submission_ticket_results
--       DROP CONSTRAINT ck_submission_ticket_results_passed_within_total;
--   ALTER TABLE app.submission_ticket_results
--       DROP CONSTRAINT ck_submission_ticket_results_total_positive;
-- Re-runnable: each add is guarded on pg_constraint, matching the
-- migrate.sh schema_migrations tracking with a belt-and-braces guard
-- (0009 convention).

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'ck_submission_ticket_results_total_positive'
          AND conrelid = 'app.submission_ticket_results'::regclass
    ) THEN
        ALTER TABLE app.submission_ticket_results
            ADD CONSTRAINT ck_submission_ticket_results_total_positive
            CHECK (tests_total >= 1);
    END IF;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'ck_submission_ticket_results_passed_within_total'
          AND conrelid = 'app.submission_ticket_results'::regclass
    ) THEN
        ALTER TABLE app.submission_ticket_results
            ADD CONSTRAINT ck_submission_ticket_results_passed_within_total
            CHECK (tests_passed >= 0 AND tests_passed <= tests_total);
    END IF;
END $$;
