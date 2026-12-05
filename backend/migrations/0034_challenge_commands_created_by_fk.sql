-- 0034_challenge_commands_created_by_fk.sql: DB-4 Q6 — the challenge-command
-- creator FK, split out of 0031 (review round 2, M1: one concern per
-- migration; 0031 owns the tenant-scoped email unique, this file owns the FK,
-- so rolling either forward or reasoning about either failure mode never
-- untangles the other).
--
-- Adds: fk_challenge_commands_created_by — app.challenge_commands.created_by
-- (UUID, nullable, 0019:129) -> app.users (id), ON DELETE RESTRICT.
--
-- Provenance (moved verbatim from 0031's body): DECISIONS Q6 was recorded as
-- "track separately unless explicitly approved"; the 2026-12-04 owner
-- directive ("fix everything in DB-4 scope; proceed with the recorded
-- recommended defaults") explicitly includes adjacent DB-4 items, so the FK
-- ships under that directive and stays annotated "pending owner
-- ratification" (DECISIONS.md D-6). Delete behavior follows the Q5 recorded
-- default (RESTRICT — retain evidence, never cascade history; same ruling as
-- 0030's FKs), and the nullable column stays nullable.
--
-- Fail-closed preflight (0004/0005/0030 convention): the guard below refuses
-- to run over dirty data — orphan command creators — with the offending count
-- in the message, so the new FK can never be built over dangling references;
-- a human must resolve the rows first (MIGRATION_RUNBOOK.md §1) and re-run
-- migrate.sh. Rows are never auto-reparented.
--
-- Idempotency: PostgreSQL has no ADD CONSTRAINT IF NOT EXISTS, so the ALTER
-- is wrapped in a pg_constraint name-guard DO-block qualified with conrelid
-- (F5 — mandatory, not stylistic; qualified so a same-named constraint on any
-- other relation can never satisfy the guard). Re-applying on a migrated
-- catalog is a no-op. Forward-only: no row is changed. Applied by
-- scripts/migrate.sh as pgadmin inside its per-file transaction (no
-- BEGIN/COMMIT here — migrate.sh's transactional contract).

-- Preflight: app.challenge_commands.created_by orphans — rows whose creator
-- no longer exists. The new FK must never be built over dangling references
-- (same discipline as 0030's execution-plane preflights).
DO $$
DECLARE
    orphan_command_creators integer;
BEGIN
    SELECT count(*) INTO orphan_command_creators
    FROM app.challenge_commands c
    LEFT JOIN app.users u ON u.id = c.created_by
    WHERE c.created_by IS NOT NULL AND u.id IS NULL;
    IF orphan_command_creators > 0 THEN
        RAISE EXCEPTION
            'cannot add fk_challenge_commands_created_by: % app.challenge_commands.created_by value(s) reference no app.users row; resolve them before migrating',
            orphan_command_creators
            USING HINT = 'Re-parent the orphan commands to a real user or NULL the stale references per MIGRATION_RUNBOOK.md §1, then re-run scripts/migrate.sh.';
    END IF;
END
$$;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'fk_challenge_commands_created_by'
          AND conrelid = 'app.challenge_commands'::regclass
    ) THEN
        ALTER TABLE app.challenge_commands ADD CONSTRAINT fk_challenge_commands_created_by
            FOREIGN KEY (created_by) REFERENCES app.users (id) ON DELETE RESTRICT;  -- Q5 default: retain evidence; created_by stays nullable (0019:129)
    END IF;
END $$;
