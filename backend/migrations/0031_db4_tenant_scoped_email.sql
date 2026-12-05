-- 0031_db4_tenant_scoped_email.sql: DB-4 Wave 3 — tenant-scoped account email
-- (authored as 0028 on base 9ed58cad; renumbered twice before merge — first
-- to 0030 for audit F-003 when origin/main consumed the 0027/0028 slots, then
-- to 0031 when the origin/main merge consumed 0026-0029).
-- uniqueness (SPEC §5.2; DECISIONS Q1/Q2 answers; AUTH_EMAIL_BRIEF.md §5).
--
-- Replaces the global unique index on app.users.email with a tenant-scoped one:
--   DROP ix_app_users_email          (0001:519 — unique on bare (email), global
--                                     across ALL tenants)
--   CREATE UNIQUE INDEX ix_app_users_tenant_email ON app.users (tenant_id, lower(email));
--
-- Why: email identity is tenant-local (Q1 recorded answer = the recommended
-- default "Tenant-local uniqueness (tenant_id, lower(email)) + server-resolved
-- slug tenant login context", AUTH_EMAIL_BRIEF.md §5/§6). The bare (email)
-- index enforced a global identity the data model never had — users already
-- carry tenant_id — and it is what made cross-tenant email reuse impossible.
-- The expression is lower(email) (not the raw string): every writer already
-- lowercases on write (routers/auth.py register; routers/admin.py
-- register_event_participant existing-account lookup) and login reads
-- lower(email) (routers/auth.py login tenant resolution block), but nothing
-- in the DB enforced case-normalized uniqueness; (tenant_id, lower(email))
-- makes the stored contract enforceable.
-- The login API gains an optional server-resolved tenant slug in the SAME
-- change (auth.py LoginIn.tenant), so AEB §5.7's forbidden ordering — flipping
-- the index before tenant-aware login ships — cannot occur: both land in one
-- deploy unit (this PR). Tenant-less logins fail closed on ambiguous emails
-- (auth.py count-probe per AEB §5.1), never picking an arbitrary row (AEB §7:
-- the cross-tenant takeover coupling).
--
-- Adjacent hardening included under the owner directive of 2026-12-04 ("fix
-- everything in DB-4 scope; proceed with the recorded recommended defaults"):
--   * fk_challenge_commands_created_by — app.challenge_commands.created_by
--     (UUID, nullable, 0019:129) -> app.users (id), ON DELETE RESTRICT.
--     This is DECISIONS Q6, which was recorded as "track separately unless
--     explicitly approved"; the owner directive explicitly includes adjacent
--     DB-4 items, so it is folded here and stays annotated "pending owner
--     ratification" (DECISIONS.md D-6). Delete behavior follows the Q5
--     recorded default (RESTRICT — retain evidence, never cascade history;
--     same ruling as 0030's FKs), and the nullable column stays nullable.
--
-- Fail-closed preflight (0004/0005/0030 convention): the guard below refuses
-- to run over dirty data — within-tenant duplicate emails or orphan command
-- creators — with the offending count (and one redacted-safe sample) in the
-- message, so the new index can never silently hide or reject bad data; a
-- human must resolve the rows first (MIGRATION_RUNBOOK.md §1) and re-run
-- migrate.sh. Rows are never auto-merged or deleted: users are referenced by
-- sessions, submissions, reviews, ledger/audit and team membership (SPEC §5.3).
--
-- Idempotency: the FK ALTER is wrapped in a pg_constraint name-guard DO-block
-- qualified with conrelid (F5 — mandatory, not stylistic; qualified so a same-
-- named constraint on another relation can never satisfy the guard), and the
-- index create/drop use IF [NOT] EXISTS. Re-applying on an already-migrated
-- catalog is a no-op (schema_migrations normally makes that moot). Forward-only:
-- no row is deleted or rewritten. Applied by scripts/migrate.sh as pgadmin
-- inside its per-file transaction (no BEGIN/COMMIT here, no CONCURRENTLY —
-- migrate.sh's transactional contract).

-- Preflight 1: duplicate lower(email) WITHIN a tenant — the direct blockers
-- for (tenant_id, lower(email)) uniqueness. (Same email ACROSS tenants is the
-- state this migration legalizes; it is never a blocker.)
DO $$
DECLARE
    duplicate_email_groups integer;
    sample_email text;
BEGIN
    SELECT count(*) INTO duplicate_email_groups
    FROM (
        SELECT 1 FROM app.users
        GROUP BY tenant_id, lower(email)
        HAVING count(*) > 1
    ) AS d;
    IF duplicate_email_groups > 0 THEN
        -- One redacted-safe sample (first two characters + masked local part,
        -- domain intact) to point the operator at the offending group without
        -- writing full account emails into migration logs.
        SELECT left(g.lemail, 2) || '***@' || split_part(g.lemail, '@', 2)
        INTO sample_email
        FROM (
            SELECT lower(email) AS lemail, count(*) AS n
            FROM app.users
            GROUP BY tenant_id, lower(email)
            HAVING count(*) > 1
            ORDER BY n DESC, lemail
            LIMIT 1
        ) AS g;
        RAISE EXCEPTION
            'cannot add ix_app_users_tenant_email: % duplicate lower(email) group(s) within a single tenant exist in app.users (sample, redacted: %); resolve them before migrating',
            duplicate_email_groups,
            sample_email
            USING HINT = 'Merge or re-mailbox the duplicate accounts manually per MIGRATION_RUNBOOK.md §1 (never auto-merge: users are referenced by sessions, submissions, reviews and ledger/audit), then re-run scripts/migrate.sh.';
    END IF;
END
$$;

-- Preflight 2: app.challenge_commands.created_by orphans — rows whose creator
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

-- Swap the email unique: drop the global bare-(email) index (0001:519), then
-- create the tenant-scoped case-normalized replacement. Order matters: the
-- preflights above guarantee the new unique can build cleanly, and the drop is
-- guarded so re-runs stay no-ops. Between this DROP and the CREATE below the
-- per-file transaction makes the swap atomic — no window exists where neither
-- index enforces anything.
DROP INDEX IF EXISTS app.ix_app_users_email;

CREATE UNIQUE INDEX IF NOT EXISTS ix_app_users_tenant_email
    ON app.users (tenant_id, lower(email));  -- Q1 default: tenant-local, case-normalized uniqueness (AEB §5.4)

-- Q6 adjacent FK (included under the 2026-12-04 owner directive; DECISIONS D-6).
-- PostgreSQL has no ADD CONSTRAINT IF NOT EXISTS: pg_constraint DO-block guard
-- is mandatory, not stylistic (F5) — qualified with conrelid so only a
-- constraint on app.challenge_commands itself satisfies the guard.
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
