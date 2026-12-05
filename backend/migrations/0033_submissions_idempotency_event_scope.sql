-- 0033_submissions_idempotency_event_scope.sql: event-scope the submission
-- idempotency replay key (DB-4 completion; PR-75 fresh-context review F-5).
--
-- 0001_init.sql made submission idempotency replay unique per
-- (author_id, idempotency_key) only. DB-4 event-scoped every participant
-- state row (0025); the submission replay path was the one write contract
-- still keyed on the author alone: a multi-membership account (two team
-- memberships in two events of one tenant) reusing a client key across
-- events was answered with the OTHER event's receipt — the participant is
-- told their event-B submission succeeded with event-A's submission_id and
-- receipt, and no event-B submission is created.
--
-- Forward-only expand/contract in one file (the 0025 convention): the old
-- per-author key is dropped only because the replacement is committed in
-- the same migration and is strictly weaker — any row set unique under the
-- 0001 key stays unique under (event_id, author_id, idempotency_key) — so
-- no existing row violates it and no data is removed. 0001 is never edited.
-- Re-runnable: the drop is IF EXISTS and the add is guarded on
-- pg_constraint (conrelid-qualified). The duplicate pre-check refuses to
-- hide pre-existing bad data; like 0025's, it can only fire on a database
-- where the 0001 constraint was removed out-of-band.

DO $$
DECLARE
    duplicate_groups integer;
BEGIN
    SELECT count(*) INTO duplicate_groups
    FROM (
        SELECT 1 FROM app.submissions
        GROUP BY event_id, author_id, idempotency_key HAVING count(*) > 1
    ) AS d;
    IF duplicate_groups > 0 THEN
        RAISE EXCEPTION
            'cannot add the event-scoped submission idempotency key: % duplicate group(s) already exist; resolve them before migrating',
            duplicate_groups
            USING HINT = 'Deduplicate the affected rows manually, then re-run scripts/migrate.sh.';
    END IF;
END
$$;

-- contract: the 0001 per-author key.
ALTER TABLE app.submissions
    DROP CONSTRAINT IF EXISTS submissions_author_id_idempotency_key_key;

-- expand: the event-scoped key.
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'ux_submissions_event_author_idempotency'
          AND conrelid = 'app.submissions'::regclass
    ) THEN
        ALTER TABLE app.submissions
            ADD CONSTRAINT ux_submissions_event_author_idempotency
            UNIQUE (event_id, author_id, idempotency_key);
    END IF;
END $$;
