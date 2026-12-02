-- 0025_event_scoped_flow_uniqueness.sql: event-scope the migration-0003
-- participant flow uniqueness keys (open-work tracker section 3 item
-- "Migration 0003 uniqueness keys still omit event_id" / DB-4 slice;
-- AUD-040).
--
-- 0003_four_level_flow.sql made participant flow state unique per user only:
--   participant_pointers  UNIQUE (user_id)
--   participant_progress  UNIQUE (user_id, level_no)
--   level_drafts          UNIQUE (author_id, level_no)
-- app.team_members only enforces UNIQUE (team_id, user_id), so the same
-- account can hold team memberships in two events of the same database. With
-- the 0003 keys the second event's flow rows then collide with the first
-- event's rows (init's ON CONFLICT DO NOTHING silently no-ops, drafts and
-- progress for one event overwrite the other): state bleeds across events.
-- The keys below scope every row to its event:
--   participant_pointers  UNIQUE (event_id, user_id)
--   participant_progress  UNIQUE (event_id, user_id, level_no)
--   level_drafts          UNIQUE (event_id, author_id, level_no)
--
-- Forward-only expand/contract in one file: the old per-user keys are dropped
-- only because the replacement constraint is committed in the same migration
-- and is strictly weaker (any row set unique under the old key stays unique
-- under the new one), so no existing row violates it and no data is removed.
-- 0003 itself is never edited. Re-runnable: drops are IF EXISTS and the adds
-- are guarded on pg_constraint, matching the migrate.sh schema_migrations
-- tracking with a belt-and-braces guard. The duplicate pre-check refuses to
-- hide pre-existing bad data (same convention as 0004 and 0005): it can only
-- fire on a database where the 0003 constraints were removed out-of-band.

DO $$
DECLARE
    duplicate_groups integer;
BEGIN
    SELECT count(*) INTO duplicate_groups
    FROM (
        SELECT 1 FROM app.participant_pointers GROUP BY event_id, user_id HAVING count(*) > 1
        UNION ALL
        SELECT 1 FROM app.participant_progress GROUP BY event_id, user_id, level_no HAVING count(*) > 1
        UNION ALL
        SELECT 1 FROM app.level_drafts GROUP BY event_id, author_id, level_no HAVING count(*) > 1
    ) AS d;
    IF duplicate_groups > 0 THEN
        RAISE EXCEPTION
            'cannot add event-scoped uniqueness keys: % duplicate group(s) already exist in the flow tables; resolve them before migrating',
            duplicate_groups
            USING HINT = 'Deduplicate the affected rows manually, then re-run scripts/migrate.sh.';
    END IF;
END
$$;

-- contract: the per-user keys (0003 default constraint names).
ALTER TABLE app.participant_pointers
    DROP CONSTRAINT IF EXISTS participant_pointers_user_id_key;
ALTER TABLE app.participant_progress
    DROP CONSTRAINT IF EXISTS participant_progress_user_id_level_no_key;
ALTER TABLE app.level_drafts
    DROP CONSTRAINT IF EXISTS level_drafts_author_id_level_no_key;

-- expand: the event-scoped keys.
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'ux_participant_pointers_event_user'
          AND conrelid = 'app.participant_pointers'::regclass
    ) THEN
        ALTER TABLE app.participant_pointers
            ADD CONSTRAINT ux_participant_pointers_event_user UNIQUE (event_id, user_id);
    END IF;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'ux_participant_progress_event_user_level'
          AND conrelid = 'app.participant_progress'::regclass
    ) THEN
        ALTER TABLE app.participant_progress
            ADD CONSTRAINT ux_participant_progress_event_user_level UNIQUE (event_id, user_id, level_no);
    END IF;
END $$;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'ux_level_drafts_event_author_level'
          AND conrelid = 'app.level_drafts'::regclass
    ) THEN
        ALTER TABLE app.level_drafts
            ADD CONSTRAINT ux_level_drafts_event_author_level UNIQUE (event_id, author_id, level_no);
    END IF;
END $$;

-- Dropping UNIQUE (user_id) also dropped its supporting index; participant
-- lookups by user alone (flow.get_pointer, the FOR UPDATE lock paths) keep an
-- index via this replacement. participant_progress and level_drafts already
-- carry ix_app_participant_progress_user_id / ix_app_level_drafts_author_id
-- from 0003, so they need no replacement.
CREATE INDEX IF NOT EXISTS ix_app_participant_pointers_user_id
    ON app.participant_pointers (user_id);
